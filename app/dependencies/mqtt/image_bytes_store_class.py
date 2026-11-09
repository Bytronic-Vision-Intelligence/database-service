"""Image bytes that camera-service sent on ``<image topic>/bytes``, held until their JSON packet is read.

With ``publish_bytes`` on, camera-service sends the encoded image as raw bytes
first, then the usual JSON packet with ``"image": true`` (or ``false`` if the
bytes could not be published). The network thread only files each bytes packet
under its message_id (R5.1); the main thread swaps the JSON packet's flag for
the image's strips with ``attach`` when it uses that packet.

Only the newest ``KEEP_PACKETS`` are held, so bytes for packets that are never
used (stale presses, topics read only now and then) cannot pile up.

Trial copy: moves into the shared mqtt_client library once proven.
"""

from __future__ import annotations

import logging
import threading
from collections import OrderedDict
from time import monotonic

from .binary_image_packet_class import BinaryImagePacketClass

logger = logging.getLogger(__name__)

#: The bytes arrive on ``<image topic>/<BYTES_TOPIC_END>``.
BYTES_TOPIC_END = "bytes"
#: Bytes packets held at once; older ones are dropped.
KEEP_PACKETS = 8


def bytes_topic_for(topic: str) -> str | None:
    """The companion topic the bytes arrive on, or None where MQTT cannot extend the filter."""
    if topic.endswith("#"):
        return None
    return f"{topic.rstrip('/')}/{BYTES_TOPIC_END}"


class ImageBytesStoreClass:
    def __init__(self, keep_packets: int = KEEP_PACKETS) -> None:
        self._keep_packets = keep_packets
        self._packets: OrderedDict[str | None, bytes] = OrderedDict()
        #: guards _packets; the network thread puts, the main thread takes (R5.3)
        self._arrived = threading.Condition()

    def put(self, payload: bytes | str) -> None:
        """Network thread: file a bytes packet under its message_id and return."""
        data = payload.encode("utf-8") if isinstance(payload, str) else payload
        try:
            header, _ = BinaryImagePacketClass.read_header(data)
        except ValueError as error:
            logger.warning("Unreadable image bytes packet (%d bytes): %s", len(data), error)
            return
        message_id = header.get("message_id")
        with self._arrived:
            self._packets[message_id] = data
            self._packets.move_to_end(message_id)
            while len(self._packets) > self._keep_packets:
                self._packets.popitem(last=False)
            self._arrived.notify_all()

    def take(self, message_id: str | None, timeout_s: float) -> BinaryImagePacketClass | None:
        """The bytes packet for ``message_id``, waiting up to ``timeout_s``; None if it never comes."""
        deadline = monotonic() + timeout_s
        with self._arrived:
            while message_id not in self._packets:
                remaining_s = deadline - monotonic()
                if remaining_s <= 0:
                    return None
                self._arrived.wait(remaining_s)
            data = self._packets.pop(message_id)
        try:
            return BinaryImagePacketClass.from_bytes(data)
        except ValueError as error:
            logger.warning("Image bytes for %s are unreadable: %s", message_id, error)
            return None

    def attach(self, message: object, topic: str, timeout_s: float) -> object:
        """Swap a JSON packet's ``"image": true/false`` for the image's strips (a tuple of bytes).

        An ``image`` that is not a true/false flag (the base64 text format, or
        no image) is left as it is. A missing image becomes None, which every
        reader already treats as "no image".
        """
        if not isinstance(message, dict) or type(message.get("image")) is not bool:
            return message
        message_id = message.get("message_id")
        if message["image"] is False:
            logger.warning("Camera could not publish the image for %s on %s", message_id, topic)
            message["image"] = None
            return message
        packet = self.take(message_id, timeout_s)
        if packet is None:
            logger.warning("No image bytes for %s on %s within %s s", message_id, topic, timeout_s)
            message["image"] = None
            return message
        message["image"] = packet.strips
        return message
