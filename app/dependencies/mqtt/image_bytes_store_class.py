"""Image bytes sent on ``<topic>/bytes``, held until the JSON packet they belong to is read.

A sender with images as raw bytes (camera-service publish_bytes, database-service
and object-matching match packets) publishes each image first as a binary packet
on ``<topic>/bytes``, then the usual JSON packet. In it, each such field is
``true`` (the bytes were published) or ``false`` (they could not be), and
``bytes_keys`` lists those fields. The network thread only files each bytes
packet under (message_id, image_id) (R5.1); the main thread swaps the flags for
the images' strips with ``attach`` when it uses that packet.

A field's image_id is the field name; camera packets name their one field
"image" and give the image_id in the packet's own ``image_id``.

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

#: The bytes arrive on ``<topic>/<BYTES_TOPIC_END>``.
BYTES_TOPIC_END = "bytes"
#: Bytes packets held at once; older ones are dropped.
KEEP_PACKETS = 16
#: The JSON packet's list of fields that were sent as bytes.
BYTES_KEYS = "bytes_keys"
#: camera-service's one image field; its image_id is the packet's own "image_id".
CAMERA_IMAGE_KEY = "image"


def bytes_topic_for(topic: str) -> str | None:
    """The companion topic the bytes arrive on, or None where MQTT cannot extend the filter."""
    if topic.endswith("#"):
        return None
    return f"{topic.rstrip('/')}/{BYTES_TOPIC_END}"


def image_fields(message: dict) -> list[str]:
    """The fields of a JSON packet whose images were sent as bytes."""
    keys = message.get(BYTES_KEYS)
    if isinstance(keys, list):
        return [key for key in keys if isinstance(key, str)]
    if type(message.get(CAMERA_IMAGE_KEY)) is bool:   # camera trial packets before bytes_keys
        return [CAMERA_IMAGE_KEY]
    return []


class ImageBytesStoreClass:
    def __init__(self, keep_packets: int = KEEP_PACKETS) -> None:
        self._keep_packets = keep_packets
        self._packets: OrderedDict[tuple[str | None, str], bytes] = OrderedDict()
        #: guards _packets; the network thread puts, the main thread takes (R5.3)
        self._arrived = threading.Condition()

    def put(self, payload: bytes | str) -> None:
        """Network thread: file a bytes packet under its (message_id, image_id) and return."""
        data = payload.encode("utf-8") if isinstance(payload, str) else payload
        try:
            header, _ = BinaryImagePacketClass.read_header(data)
        except ValueError as error:
            logger.warning("Unreadable image bytes packet (%d bytes): %s", len(data), error)
            return
        key = (header.get("message_id"), str(header.get("image_id")))
        with self._arrived:
            self._packets[key] = data
            self._packets.move_to_end(key)
            while len(self._packets) > self._keep_packets:
                self._packets.popitem(last=False)
            self._arrived.notify_all()

    def take(self, message_id: str | None, image_id: str, timeout_s: float) -> BinaryImagePacketClass | None:
        """The bytes packet for this image, waiting up to ``timeout_s``; None if it never comes."""
        key = (message_id, str(image_id))
        deadline = monotonic() + timeout_s
        with self._arrived:
            while key not in self._packets:
                remaining_s = deadline - monotonic()
                if remaining_s <= 0:
                    return None
                self._arrived.wait(remaining_s)
            data = self._packets.pop(key)
        try:
            return BinaryImagePacketClass.from_bytes(data)
        except ValueError as error:
            logger.warning("Image bytes for %s / %s are unreadable: %s", message_id, image_id, error)
            return None

    def attach(self, message: object, topic: str, timeout_s: float) -> object:
        """Swap each image field's true/false flag for that image's strips (a tuple of bytes).

        Fields not sent as bytes (base64 text, plain values) are left as they
        are. A missing image becomes None, which every reader already treats as
        "no image". The wait for all of a packet's images shares one timeout.
        """
        if not isinstance(message, dict):
            return message
        message_id = message.get("message_id")
        deadline = monotonic() + timeout_s
        for field in image_fields(message):
            flag = message.get(field)
            if type(flag) is not bool:
                continue
            image_id = message.get("image_id") if field == CAMERA_IMAGE_KEY else field
            if flag is False:
                logger.warning("Sender could not publish %s for %s on %s", field, message_id, topic)
                message[field] = None
                continue
            packet = self.take(message_id, str(image_id), max(0.0, deadline - monotonic()))
            if packet is None:
                logger.warning("No %s bytes for %s on %s within %s s", field, message_id, topic, timeout_s)
                message[field] = None
                continue
            message[field] = packet.strips
        message.pop(BYTES_KEYS, None)
        return message
