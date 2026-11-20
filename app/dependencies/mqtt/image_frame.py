"""camera-service image messages -> numpy images.

The camera publishes each image as a binary frame: bytes 0-3 are the JSON header's length
(unsigned 32-bit big-endian), then the UTF-8 JSON header
{message_id, source, date_time, encoding, width, height, pixel_format, ...}, then the body.
encoding "raw" means the body is the pixels; "jpg" and "png" mean an encoded file.
"""

from __future__ import annotations

import json
import struct
from typing import Any, Dict, Tuple, Union

import cv2
import numpy as np

HEADER_LENGTH = struct.Struct(">I")
RAW = "raw"
ENCODED = ("jpg", "jpeg", "png")
CHANNELS = {"bgr8": 3, "mono8": 1, "mono16": 1}
DTYPES = {"bgr8": np.uint8, "mono8": np.uint8, "mono16": np.uint16}


class ImageFrameError(ValueError):
    """A payload that is not a camera frame, or an image that cannot be decoded."""


def unpack_frame(payload: Union[bytes, bytearray, memoryview]) -> Tuple[Dict[str, Any], memoryview]:
    """The frame's JSON header and its body (a view into payload, not a copy)."""
    view = memoryview(payload)
    if len(view) < HEADER_LENGTH.size:
        raise ImageFrameError(f"frame of {len(view)} bytes is shorter than its length prefix")
    (header_length,) = HEADER_LENGTH.unpack_from(view)
    body_start = HEADER_LENGTH.size + header_length
    if body_start > len(view):
        raise ImageFrameError(f"header length {header_length} overruns the {len(view)}-byte frame")
    try:
        header = json.loads(bytes(view[HEADER_LENGTH.size:body_start]).decode("utf-8"))
    except (UnicodeDecodeError, ValueError) as error:
        raise ImageFrameError(f"frame header is not UTF-8 JSON: {error}") from error
    if not isinstance(header, dict):
        raise ImageFrameError(f"frame header is not a JSON object: {type(header).__name__}")
    return header, view[body_start:]


def pack_frame(header: Dict[str, Any], body: bytes = b"") -> bytes:
    """A frame as the camera builds it; used by tests and tools."""
    header_bytes = json.dumps(header, separators=(",", ":")).encode("utf-8")
    return HEADER_LENGTH.pack(len(header_bytes)) + header_bytes + bytes(body)


def decode_image(header: Dict[str, Any], body: Union[bytes, memoryview]) -> np.ndarray:
    """The image the frame carries, as BGR (bgr8, jpg, png) or single-channel (mono)."""
    encoding = str(header.get("encoding", RAW)).lower()
    if encoding in ENCODED:
        image = cv2.imdecode(np.frombuffer(body, np.uint8), cv2.IMREAD_UNCHANGED)
        if image is None:
            raise ImageFrameError(f"{encoding} body of {len(body)} bytes could not be decoded")
        return image
    if encoding != RAW:
        raise ImageFrameError(f"unknown image encoding {encoding!r}")
    return _raw_pixels(header, body)


def _raw_pixels(header: Dict[str, Any], body: Union[bytes, memoryview]) -> np.ndarray:
    pixel_format = str(header.get("pixel_format", "")).lower()
    if pixel_format not in CHANNELS:
        raise ImageFrameError(f"unknown pixel_format {pixel_format!r}")
    try:
        width, height = int(header["width"]), int(header["height"])
    except (KeyError, TypeError, ValueError) as error:
        raise ImageFrameError("raw frame header needs integer width and height") from error
    channels = CHANNELS[pixel_format]
    dtype = DTYPES[pixel_format]
    expected = width * height * channels * np.dtype(dtype).itemsize
    if len(body) != expected:
        raise ImageFrameError(
            f"{pixel_format} {width}x{height} needs {expected} bytes, the body has {len(body)}"
        )
    pixels = np.frombuffer(body, dtype=dtype)
    shape = (height, width, channels) if channels > 1 else (height, width)
    return pixels.reshape(shape)


def to_model_input(image: np.ndarray) -> np.ndarray:
    """A 3-channel 8-bit image for the model: mono is spread to BGR, 16-bit scaled to 8."""
    if image.dtype == np.uint16:
        image = (image >> 8).astype(np.uint8)
    if image.ndim == 2:
        return cv2.cvtColor(image, cv2.COLOR_GRAY2BGR)
    if image.shape[2] == 4:
        return cv2.cvtColor(image, cv2.COLOR_BGRA2BGR)
    return image
