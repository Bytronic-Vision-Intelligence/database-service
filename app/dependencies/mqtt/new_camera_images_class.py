"""Images from camera-service-new, read on arrival and stored in the format the database has always held.

The new camera sends raw pixels: either a small JSON image notice naming a shared-memory slot
(publish.image_transport: shared_memory) or a binary frame on the image topic, possibly as a chunk
trail on ``<topic>/<n>`` (mqtt). Opt-in per topic with ``camera_format: new``; without it the
topic behaves as it always did (JSON packet, optionally with ``<topic>/bytes``).

This service is not the acknowledging reader of either camera (the analysis services are), so
``SharedImageReader(acknowledge=False)``. Without an acknowledgement the camera reclaims the slot
after its reclaim time, so each image is copied the moment its notice arrives (network thread) and
only the encoding is handed to a worker thread. The encoding is the slow part (a 15 MB colour frame),
and it must not hold up the instruction cycle or the next notice.

The encoded image then takes the route a legacy image takes: its bytes go into the topic's
``ImageBytesStoreClass`` and a JSON ``{"message_id", "image": true, "image_id"}`` into the topic's
queue, so pairing with the HMI instruction (``check_for_matching_message``), ``wait_in_search`` and
``image_to_storage`` are unchanged.

Stored formats (same as the old camera-service ``encode_image_to_bytes``, in one strip):
    8-bit pixels (bgr8, mono8) -> JPEG, OpenCV's default quality (95)
    16-bit pixels (mono16)     -> PNG, 16-bit, lossless

Units: when the camera sends its height scale with the image (``depth_counts``: the pixels are raw
counts, mm = (count - zero) * mm_per_count), the JSON packet also carries ``<topic name>_units``,
that scale as JSON text, so a ``<topic name>_units`` column (e.g. ``depth_data_units``) stores it
next to the image. Without a scale the key is absent and the column is left empty (NULL).
"""

from __future__ import annotations

import json
import logging
import threading
from queue import Empty, Full, Queue
from time import perf_counter
from typing import Any, Dict, Optional, Tuple

import cv2
import numpy as np

from .binary_image_packet_class import BinaryImagePacketClass
from .chunk_assembler import ChunkAssembler
from .image_bytes_store_class import ImageBytesStoreClass
from .image_frame import ImageFrameError, decode_image, unpack_frame
from .shared_image_reader import SharedImageError, SharedImageReader, is_image_notice

logger = logging.getLogger(__name__)

#: ``camera_format`` values of a topic.
LEGACY_FORMAT = "legacy"
NEW_FORMAT = "new"
#: Suffix of the packet key (and column) that holds an image's units: depth_data -> depth_data_units.
UNITS_SUFFIX = "_units"
#: Images waiting to be encoded; when the encoder falls behind, the oldest is dropped.
ENCODE_QUEUE_SIZE = 4
CHUNK_TIMEOUT_S = 5.0
MAX_PENDING_IMAGES = 4


def encode_pixels(pixels: np.ndarray) -> bytes:
    """The stored form of an image: JPEG for 8-bit pixels, 16-bit PNG for 16-bit ones."""
    if pixels.dtype == np.uint16:
        ok, encoded = cv2.imencode(".png", pixels)
    else:
        ok, encoded = cv2.imencode(".jpg", pixels)
    if not ok:
        raise RuntimeError(f"Failed to encode a {pixels.dtype} image of shape {pixels.shape}")
    return encoded.tobytes()


class NewCameraImageReceiverClass:
    """One image topic of camera-service-new.

    ``on_message`` runs on the MQTT network thread and returns as soon as the pixels are copied;
    a daemon thread encodes them and files the result for the main thread.
    """

    def __init__(self, topic: str, image_id: str, image_bytes: ImageBytesStoreClass, queue: Queue,
                 encode_queue_size: int = ENCODE_QUEUE_SIZE) -> None:
        self.topic = topic
        self.image_id = image_id
        self._image_bytes = image_bytes
        self._queue = queue
        self._shared_images = SharedImageReader(acknowledge=False)
        self._assembler = ChunkAssembler(topic, CHUNK_TIMEOUT_S, MAX_PENDING_IMAGES)
        self._jobs: "Queue[Tuple[Optional[str], np.ndarray, Optional[str]]]" = Queue(maxsize=encode_queue_size)
        #: milliseconds the last encode took, for the timing report
        self.last_encode_ms: Optional[float] = None
        self._thread = threading.Thread(target=self._encode_forever, daemon=True)
        self._thread.start()

    def on_message(self, topic: str, payload: object) -> None:
        """Network thread: copy the pixels out of the notice or frame, queue them, return."""
        data = payload.encode("utf-8") if isinstance(payload, str) else bytes(payload)  # type: ignore[arg-type]
        try:
            received = self._receive(topic, data)
        except (ImageFrameError, SharedImageError) as error:
            # as if the image never came: the instruction's wait for it times out as it always has
            logger.warning("Ignored message on %s: %s", topic, error)
            return
        if received is None:
            return
        header, pixels = received
        self._submit(header.get("message_id"), pixels, units_of(header))

    def _receive(self, topic: str, payload: bytes) -> Optional[Tuple[Dict[str, Any], np.ndarray]]:
        if topic == self.topic and is_image_notice(payload):
            return self._shared_images.read(payload)
        frame = self._assembler.add(topic, payload)
        if frame is None:
            return None
        header, body = unpack_frame(frame)
        return header, decode_image(header, body)

    def _submit(self, message_id: Optional[str], pixels: np.ndarray, units: Optional[str] = None) -> None:
        while True:
            try:
                self._jobs.put_nowait((message_id, pixels, units))
                return
            except Full:
                try:
                    dropped, _, _ = self._jobs.get_nowait()
                    logger.warning("Encoder is behind; dropped image %s on %s", dropped, self.topic)
                except Empty:
                    pass

    def _encode_forever(self) -> None:
        while True:
            message_id, pixels, units = self._jobs.get()
            try:
                self.encode_and_file(message_id, pixels, units)
            except Exception:  # noqa: BLE001 - one bad image must not stop the encoder
                logger.exception("Image %s on %s could not be encoded", message_id, self.topic)

    def encode_and_file(self, message_id: Optional[str], pixels: np.ndarray, units: Optional[str] = None) -> None:
        """Encode, then file the bytes and queue the JSON packet that points at them (in that order).
        units, when given, goes in the packet as ``<image_id>_units``."""
        started = perf_counter()
        encoded = encode_pixels(pixels)
        self.last_encode_ms = (perf_counter() - started) * 1000.0
        logger.debug("Encoded image %s on %s: %s %dx%d -> %d bytes in %.0f ms", message_id, self.topic,
                     pixels.dtype, pixels.shape[1], pixels.shape[0], len(encoded), self.last_encode_ms)
        packet = BinaryImagePacketClass(message_id=message_id, image_id=self.image_id, strips=(encoded,))
        self._image_bytes.put(packet.to_bytes())
        packet_json: Dict[str, Any] = {"message_id": message_id, "image": True, "image_id": self.image_id}
        if units is not None:
            packet_json[self.image_id + UNITS_SUFFIX] = units
        self._queue.put(json.dumps(packet_json))


def units_of(header: Dict[str, Any]) -> Optional[str]:
    """The image's units to store: its depth_counts scale as JSON text, or None when it has none.
    A malformed scale is stored as None with a warning rather than losing the image."""
    scale = header.get("depth_counts")
    if scale is None:
        return None
    if (not isinstance(scale, dict) or set(scale) != {"zero", "mm_per_count"}
            or not all(isinstance(scale[key], (int, float)) and not isinstance(scale[key], bool) for key in scale)):
        logger.warning("Image %s: depth_counts %r is not {zero, mm_per_count}; units not stored",
                       header.get("message_id"), scale)
        return None
    return json.dumps({"zero": scale["zero"], "mm_per_count": scale["mm_per_count"]})
