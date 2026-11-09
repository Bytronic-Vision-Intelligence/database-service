"""Trial: publish images as raw bytes instead of base64 inside JSON.

Once proven, this moves into the shared mqtt_client library.
"""

from __future__ import annotations

import dataclasses
import logging

from mqtt_client import MQTTClientError

from .binary_image_packet_class import MAGIC, BinaryImagePacketClass

logger = logging.getLogger(__name__)

#: The bytes go on ``<topic>/<BYTES_TOPIC_END>``, next to the JSON packet's topic.
BYTES_TOPIC_END = "bytes"
#: The JSON packet's list of fields that were sent as bytes.
BYTES_KEYS = "bytes_keys"


def publish_image_bytes(client, topic: str, packet: BinaryImagePacketClass) -> bool:
    """Publish ``packet`` as raw bytes; True once the client has queued it, False if it could not."""
    try:
        client.publish(topic, packet.to_bytes())
    except MQTTClientError as error:
        logger.warning("Image %s for %s (%d bytes) not published on %s: %s",
                       packet.image_id, packet.message_id, packet.size_bytes, topic, error)
        return False
    return True


def image_packet_for(value: object, message_id: str | None, field: str) -> BinaryImagePacketClass | None:
    """The bytes packet for a field holding an image, or None for any other value.

    An image is either its strips (a tuple of bytes, as received) or a stored
    binary packet (bytes starting with MAGIC), re-stamped with this message_id.
    """
    if isinstance(value, (tuple, list)) and value and all(isinstance(s, (bytes, bytearray)) for s in value):
        return BinaryImagePacketClass(message_id=message_id, image_id=field, strips=tuple(bytes(s) for s in value))
    if isinstance(value, (bytes, bytearray)) and bytes(value[:len(MAGIC)]) == MAGIC:
        try:
            stored = BinaryImagePacketClass.from_bytes(bytes(value))
        except ValueError as error:
            logger.warning("Stored image in %s is unreadable, not sent: %s", field, error)
            return None
        return dataclasses.replace(stored, message_id=message_id, image_id=field)
    return None


def publish_with_image_bytes(client, topic: str, payload: dict) -> None:
    """Publish ``payload`` with each image field sent as bytes on ``<topic>/bytes`` first.

    Each image field becomes true/false (were its bytes published) and
    ``bytes_keys`` lists them; a packet without images goes out unchanged.
    """
    message_id = payload.get("message_id")
    bytes_topic = f"{topic.rstrip('/')}/{BYTES_TOPIC_END}"
    fields = []
    for field, value in list(payload.items()):
        packet = image_packet_for(value, message_id, field)
        if packet is None:
            continue
        payload[field] = publish_image_bytes(client, bytes_topic, packet)
        fields.append(field)
    if fields:
        payload[BYTES_KEYS] = fields
    else:
        payload.pop(BYTES_KEYS, None)
    client.publish(topic, payload)
