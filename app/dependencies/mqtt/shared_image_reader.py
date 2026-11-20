"""Reads images the camera service put in shared memory (publish.image_transport: shared_memory).

Self-contained (standard library and numpy), so other services copy this file verbatim:
docs/shared-memory-image-consumers.md in the MagnaPower orchestrator repository.

The camera then publishes, on the image topic, a JSON image notice instead of the image itself:
{message_id, source, date_time, encoding: raw, width, height, pixel_format, transport:
"shared_memory", pool, slot, sequence, image_bytes}. The image is in the shared-memory block
"<pool>_<slot>" on this machine. The pool's layout, in the block named "<pool>" (little-endian):

    bytes 0-23   magic b"CIMG", layout version (uint32, 1), slot count (uint32), 0 (uint32),
                 slot bytes (uint64)
    bytes 64-    sequence[slot count] (uint64), then acknowledged[slot count] (uint64)

Only the camera writes images and sequence numbers; this reader only writes acknowledged[slot],
after copying. No lock: the reader checks the slot's sequence before and after the copy, and a
change means the camera reused the slot (it does so only once an image has waited unread for
its reclaim time), so the copy is discarded. The camera's definition document is the contract.
"""

from __future__ import annotations

import json
import logging
import struct
import sys
from multiprocessing import shared_memory
from typing import Any, Dict, List, Optional, Tuple

import numpy as np

logger = logging.getLogger(__name__)

PIXEL_FORMATS = {"bgr8": (np.dtype(np.uint8), 3), "mono8": (np.dtype(np.uint8), 1), "mono16": (np.dtype("<u2"), 1)}
"""pixel_format -> (dtype, channels), as the camera's raw image layout defines them."""


class SharedImageError(ValueError):
    """An image notice that cannot be read: malformed, its pool gone, or its image overwritten.
    Skip that image; never inspect anything."""

TRANSPORT = "shared_memory"
CONTROL_MAGIC = b"CIMG"
LAYOUT_VERSION = 1
CONTROL_HEADER = struct.Struct("<4sIIIQ")
ARRAYS_OFFSET = 64
SEQUENCE_DTYPE = np.dtype("<u8")
TRACK_ARGUMENT_FROM = (3, 13)
"""SharedMemory(track=False) exists from Python 3.13. Before it, attaching on Linux registers the
block with this process's resource tracker, which would remove the camera's pool when the worker
exits, so the block is unregistered by hand."""


def is_image_notice(payload: bytes) -> bool:
    """A JSON object on the image topic; an image frame starts with its 4-byte header length,
    whose first byte is 0 for any header under 16 MB."""
    return payload[:1] == b"{"


class _Pool:
    """One attached pool: the control block, its slots, and views of the two arrays."""

    def __init__(self, name: str) -> None:
        self.name = name
        self.control = _attach(name)
        magic, version, slot_count, _, slot_bytes = CONTROL_HEADER.unpack_from(self.control.buf, 0)
        if magic != CONTROL_MAGIC or version != LAYOUT_VERSION:
            self.control.close()
            raise SharedImageError(f"shared-memory pool {name} has layout {magic!r} v{version}, expected v1")
        self.slot_bytes = slot_bytes
        self.slots = [_attach(f"{name}_{slot}") for slot in range(slot_count)]
        acknowledged_at = ARRAYS_OFFSET + SEQUENCE_DTYPE.itemsize * slot_count
        self.sequences = np.ndarray((slot_count,), SEQUENCE_DTYPE, self.control.buf, ARRAYS_OFFSET)
        self.acknowledged = np.ndarray((slot_count,), SEQUENCE_DTYPE, self.control.buf, acknowledged_at)

    def close(self) -> None:
        del self.sequences, self.acknowledged
        for block in (self.control, *self.slots):
            block.close()


class SharedImageReader:
    """Main thread only. Stays attached to the camera's current pool, and moves to the new one
    when the camera restarts (every start has a new pool name).

    acknowledge=False reads without freeing slots, for a second service on the same camera: the
    pool tracks one acknowledging reader, which must be the one that has to see every image."""

    def __init__(self, acknowledge: bool = True) -> None:
        self._pool: Optional[_Pool] = None
        self._acknowledge = acknowledge

    def read(self, payload: bytes) -> Tuple[Dict[str, Any], np.ndarray]:
        """(the notice, the image as a numpy array the reader owns). SharedImageError if the
        notice is not one, its pool is gone, or the image was overwritten before or while it was
        copied."""
        notice = _notice(payload)
        pool = self._attached(str(notice["pool"]))
        slot, sequence, image_bytes = (int(notice[key]) for key in ("slot", "sequence", "image_bytes"))
        if not 0 <= slot < len(pool.slots) or image_bytes > pool.slot_bytes:
            raise SharedImageError(f"notice names slot {slot} of {image_bytes} bytes, outside pool {pool.name}")
        if int(pool.sequences[slot]) != sequence:
            raise SharedImageError(f"image {notice['message_id']} was overwritten before it was read")
        data = np.frombuffer(pool.slots[slot].buf, np.uint8, count=image_bytes).copy()
        if int(pool.sequences[slot]) != sequence:
            raise SharedImageError(f"image {notice['message_id']} was overwritten while it was read")
        if self._acknowledge:
            pool.acknowledged[slot] = sequence
        return notice, _pixels(notice, data)

    def close(self) -> None:
        if self._pool is not None:
            self._pool.close()
            self._pool = None

    def _attached(self, name: str) -> _Pool:
        if self._pool is not None and self._pool.name == name:
            return self._pool
        self.close()
        try:
            self._pool = _Pool(name)
        except FileNotFoundError as error:
            raise SharedImageError(f"shared-memory pool {name} does not exist (camera stopped?)") from error
        logger.info("Reading images from shared-memory pool %s", name)
        return self._pool


def _notice(payload: bytes) -> Dict[str, Any]:
    try:
        notice = json.loads(payload)
    except ValueError as error:
        raise SharedImageError(f"image notice is not JSON: {error}") from error
    required: List[str] = ["message_id", "pool", "slot", "sequence", "image_bytes", "width", "height"]
    if not isinstance(notice, dict) or notice.get("transport") != TRANSPORT:
        raise SharedImageError("JSON on the image topic is not a shared-memory image notice")
    missing = [key for key in required if key not in notice]
    if missing:
        raise SharedImageError(f"image notice has no {', '.join(missing)}")
    return notice


def _attach(name: str) -> shared_memory.SharedMemory:
    """Attach without ever removing the block: it belongs to the camera."""
    if sys.version_info >= TRACK_ARGUMENT_FROM:
        return shared_memory.SharedMemory(name=name, track=False)  # type: ignore[call-arg]
    block = shared_memory.SharedMemory(name=name)
    if sys.platform != "win32":
        from multiprocessing import resource_tracker  # noqa: PLC0415 - POSIX only

        resource_tracker.unregister(block._name, "shared_memory")  # type: ignore[attr-defined]
    return block


def _pixels(notice: Dict[str, Any], data: np.ndarray) -> np.ndarray:
    """The copied bytes as an array: (height, width, 3) for bgr8, (height, width) for mono."""
    pixel_format = str(notice.get("pixel_format"))
    if notice.get("encoding") != "raw" or pixel_format not in PIXEL_FORMATS:
        raise SharedImageError(f"notice describes {notice.get('encoding')} {pixel_format}, expected raw "
                               f"{', '.join(PIXEL_FORMATS)}")
    dtype, channels = PIXEL_FORMATS[pixel_format]
    width, height = int(notice["width"]), int(notice["height"])
    if data.nbytes != width * height * channels * dtype.itemsize:
        raise SharedImageError(f"{pixel_format} {width}x{height} needs {width * height * channels * dtype.itemsize} "
                               f"bytes, the notice gives {data.nbytes}")
    shape = (height, width, channels) if channels > 1 else (height, width)
    return data.view(dtype).reshape(shape)
