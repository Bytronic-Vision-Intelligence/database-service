"""Reassembles the camera's chunk trail into one image frame.

An image larger than the camera's chunking.max_message_bytes arrives as frames on
<image_topic>/<n> with header {message_id, chunk: n} and a slice of the image frame as body,
then a frame on <image_topic> with header {message_id, chunk_count} and an empty body. Joining
the slices in order gives the original image frame.
"""

from __future__ import annotations

import logging
import time
from collections import OrderedDict
from typing import Callable, Dict, Optional, Union

from .image_frame import ImageFrameError, unpack_frame

logger = logging.getLogger(__name__)


class _Trail:
    def __init__(self, started_at: float) -> None:
        self.started_at = started_at
        self.chunks: Dict[int, bytes] = {}
        self.chunk_count: Optional[int] = None


class ChunkAssembler:
    """Main thread only. Holds at most max_pending trails; a trail older than timeout_s is
    dropped, so a lost chunk never holds memory for long."""

    def __init__(
            self,
            image_topic: str,
            timeout_s: float = 5.0,
            max_pending: int = 4,
            clock: Callable[[], float] = time.monotonic,
            ) -> None:
        self._image_topic = image_topic
        self._timeout_s = timeout_s
        self._max_pending = max_pending
        self._clock = clock
        self._trails: "OrderedDict[str, _Trail]" = OrderedDict()

    @property
    def pending(self) -> int:
        return len(self._trails)

    def add(self, topic: str, payload: Union[bytes, bytearray]) -> Optional[bytes]:
        """The complete image frame once a message finishes one, else None.

        A message on the image topic that is not a chunk-trail closer is already a whole
        frame and is returned as it is."""
        self._expire()
        header, body = unpack_frame(payload)
        if topic == self._image_topic:
            if "chunk_count" not in header:
                return bytes(payload)
            return self._close(header)
        if not topic.startswith(self._image_topic + "/"):
            raise ImageFrameError(f"message on unexpected topic {topic}")
        self._chunk(header, body)
        return self._complete(str(header.get("message_id")))

    def _chunk(self, header: dict, body: memoryview) -> None:
        message_id = str(header.get("message_id"))
        try:
            index = int(header["chunk"])
        except (KeyError, TypeError, ValueError) as error:
            raise ImageFrameError("chunk header needs an integer chunk") from error
        self._trail(message_id).chunks[index] = bytes(body)

    def _close(self, header: dict) -> Optional[bytes]:
        message_id = str(header.get("message_id"))
        try:
            self._trail(message_id).chunk_count = int(header["chunk_count"])
        except (TypeError, ValueError) as error:
            raise ImageFrameError("chunk_count is not an integer") from error
        return self._complete(message_id)

    def _trail(self, message_id: str) -> _Trail:
        trail = self._trails.get(message_id)
        if trail is None:
            while len(self._trails) >= self._max_pending:
                dropped, old = self._trails.popitem(last=False)
                logger.warning("Dropped incomplete image %s: %d chunks received", dropped, len(old.chunks))
            trail = _Trail(self._clock())
            self._trails[message_id] = trail
        return trail

    def _complete(self, message_id: str) -> Optional[bytes]:
        trail = self._trails.get(message_id)
        if trail is None or trail.chunk_count is None:
            return None
        if any(index not in trail.chunks for index in range(trail.chunk_count)):
            return None
        del self._trails[message_id]
        return b"".join(trail.chunks[index] for index in range(trail.chunk_count))

    def _expire(self) -> None:
        now = self._clock()
        for message_id in [m for m, t in self._trails.items() if now - t.started_at > self._timeout_s]:
            trail = self._trails.pop(message_id)
            logger.warning(
                "Dropped image %s after %.1f s: %d of %s chunks received",
                message_id, self._timeout_s, len(trail.chunks), trail.chunk_count,
            )
