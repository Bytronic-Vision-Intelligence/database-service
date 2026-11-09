"""Images as the database stores them: raw bytes, in the same binary packet they travel in.

A stored image is a BinaryImagePacketClass (prefix, small JSON header with the
strip lengths, then the encoded strips) with no message_id. It goes into a BLOB
column as it is, and out again re-stamped with the press's message_id, so an
image is never base64 encoded or decoded on its way through the database (R6.6).

Images still arriving as base64 text (a camera with publish_bytes off) are
decoded once here, on the way in, so every new row is stored the same way.
"""

from __future__ import annotations

import binascii
from base64 import b64decode

from dependencies.mqtt.binary_image_packet_class import MAGIC, BinaryImagePacketClass

#: Separator between the base64 of each strip in the text format.
STRIP_SEPARATOR = "|"


def image_to_storage(image: object, column: str) -> object:
    """The bytes to store for an image (strips or base64 text); anything else is returned unchanged."""
    if isinstance(image, (bytes, bytearray)) and bytes(image[:len(MAGIC)]) == MAGIC:
        return bytes(image)
    strips = _strips(image)
    if strips is None:
        return image
    return BinaryImagePacketClass(message_id=None, image_id=column, strips=strips).to_bytes()


def _strips(image: object) -> tuple[bytes, ...] | None:
    """An image's encoded strips, from raw strips or from base64 text; None if it is not an image."""
    if isinstance(image, (tuple, list)) and image and all(isinstance(s, (bytes, bytearray)) for s in image):
        return tuple(bytes(s) for s in image)
    if isinstance(image, str) and image:
        try:
            return tuple(b64decode(part + "=" * (-len(part) % 4), validate=True)
                         for part in image.split(STRIP_SEPARATOR))
        except (binascii.Error, ValueError):
            return None
    return None
