"""Images as the database stores them: base64 text, strips joined by "|".

camera-service can send an image as raw bytes (publish_bytes); it then reaches
this service as a tuple of strips. Base64 is only needed to store it as text,
so it is encoded here, once, on the way into storage (R6.6). Stored rows are
identical whichever way the image arrived.
"""

from __future__ import annotations

from base64 import b64encode

#: Separator between the base64 of each strip, as camera-service uses on the wire.
STRIP_SEPARATOR = "|"


def image_to_storage_text(image: object) -> object:
    """Base64 text for an image received as raw strips; anything else is returned unchanged."""
    if not isinstance(image, (tuple, list)) or not all(isinstance(strip, (bytes, bytearray)) for strip in image):
        return image
    return STRIP_SEPARATOR.join(b64encode(strip).decode("ascii") for strip in image)
