"""camera_format: new -- images from camera-service-new, read on arrival and stored as before."""

import json
import struct
import time
from multiprocessing import shared_memory

import cv2
import numpy as np
import pytest

from app.dependencies.image_storage_functions import image_to_storage
from app.dependencies.mqtt.binary_image_packet_class import BinaryImagePacketClass
from app.dependencies.mqtt.image_frame import pack_frame
from app.dependencies.mqtt.new_camera_images_class import NewCameraImageReceiverClass, encode_pixels, units_of
from app.dependencies.mqtt.topic import Topic, check_for_matching_message

IMAGE_TOPIC = "site/camera/colour_1/image"


def _topic(**extra):
    return Topic({"mqtt_ip": "unused", "mqtt_port": 0},
                 {"name": "colour_data", "topic": IMAGE_TOPIC, "is_subscribe": False,
                  "is_trigger": False, "timout": 1.0, **extra})


def _receiver(topic):
    """A receiver wired to a topic's store and queue, without a broker."""
    return NewCameraImageReceiverClass(IMAGE_TOPIC, topic.name, topic.image_bytes, topic.queue)


def _wait_encoded(topic):
    """The encoder is a daemon thread: wait for its JSON packet to reach the topic's queue."""
    deadline = time.monotonic() + 5
    while topic.queue.empty() and time.monotonic() < deadline:
        time.sleep(0.01)


def _colour(width=64, height=48):
    return np.random.default_rng(1).integers(0, 255, (height, width, 3), dtype=np.uint8)


def _depth(width=64, height=48):
    depth = np.random.default_rng(2).integers(0, 65535, (height, width), dtype=np.uint16)
    depth[0, :] = 0
    return depth


def _header(pixels, message_id, pixel_format):
    return {"message_id": message_id, "source": "camera", "date_time": "now", "encoding": "raw",
            "width": pixels.shape[1], "height": pixels.shape[0], "pixel_format": pixel_format}


def _decode(stored_packet):
    packet = BinaryImagePacketClass.from_bytes(stored_packet)
    assert len(packet.strips) == 1
    return cv2.imdecode(np.frombuffer(packet.strips[0], np.uint8), cv2.IMREAD_UNCHANGED)


# ---- encoding ----------------------------------------------------------------

def test_8_bit_pixels_are_stored_as_jpeg_and_16_bit_as_lossless_png():
    colour, depth = _colour(), _depth()

    jpeg, png = encode_pixels(colour), encode_pixels(depth)

    assert jpeg == cv2.imencode(".jpg", colour)[1].tobytes()   # OpenCV's default quality, as before
    assert jpeg[:2] == b"\xff\xd8"
    assert png[:8] == b"\x89PNG\r\n\x1a\n"
    decoded = cv2.imdecode(np.frombuffer(png, np.uint8), cv2.IMREAD_UNCHANGED)
    assert decoded.dtype == np.uint16 and np.array_equal(decoded, depth)


# ---- binary frame over mqtt ----------------------------------------------------

def test_a_binary_frame_is_stored_and_pairs_with_its_message_id():
    topic = _topic(camera_format="new")
    colour = _colour()
    receiver = _receiver(topic)

    receiver.on_message(IMAGE_TOPIC, pack_frame(_header(colour, "m1", "bgr8"), colour.tobytes()))
    _wait_encoded(topic)

    message = check_for_matching_message(topic, "m1")
    image = _decode(image_to_storage(message["image"], "colour_data"))
    assert image.shape == colour.shape


def test_a_chunk_trail_is_joined_before_it_is_stored():
    topic = _topic(camera_format="new")
    depth = _depth()
    frame = pack_frame(_header(depth, "m2", "mono16"), depth.tobytes())
    half = len(frame) // 2
    receiver = _receiver(topic)

    receiver.on_message(IMAGE_TOPIC + "/1", pack_frame({"message_id": "m2", "chunk": 1}, frame[half:]))
    receiver.on_message(IMAGE_TOPIC + "/0", pack_frame({"message_id": "m2", "chunk": 0}, frame[:half]))
    assert topic.queue.empty()
    receiver.on_message(IMAGE_TOPIC, pack_frame({"message_id": "m2", "chunk_count": 2}))
    _wait_encoded(topic)

    image = _decode(image_to_storage(check_for_matching_message(topic, "m2")["image"], "depth_data"))
    assert np.array_equal(image, depth)


def test_an_image_for_an_earlier_instruction_is_skipped_as_stale():
    topic = _topic(camera_format="new")
    colour = _colour()
    receiver = _receiver(topic)

    receiver.on_message(IMAGE_TOPIC, pack_frame(_header(colour, "old", "bgr8"), colour.tobytes()))
    receiver.on_message(IMAGE_TOPIC, pack_frame(_header(colour, "new", "bgr8"), colour.tobytes()))
    time.sleep(0.5)

    assert check_for_matching_message(topic, "new")["image"] is not None


def test_a_bad_frame_is_ignored_so_the_wait_times_out(caplog):
    topic = _topic(camera_format="new", timout=0.2)
    receiver = _receiver(topic)

    receiver.on_message(IMAGE_TOPIC, b"\x00\x00\x00\x09garbage!!")

    assert check_for_matching_message(topic, "m1") == {"image": None}
    assert "Ignored message" in caplog.text


# ---- shared memory -------------------------------------------------------------

class _Pool:
    """A one-slot camera pool, laid out as the image notice contract describes."""

    def __init__(self, name, slot_bytes):
        self.name = name
        self.control = shared_memory.SharedMemory(name=name, create=True, size=64 + 16)
        struct.pack_into("<4sIIIQ", self.control.buf, 0, b"CIMG", 1, 1, 0, slot_bytes)
        self.slot = shared_memory.SharedMemory(name=f"{name}_0", create=True, size=slot_bytes)
        self.sequences = np.ndarray((1,), "<u8", self.control.buf, 64)
        self.acknowledged = np.ndarray((1,), "<u8", self.control.buf, 72)

    def put(self, pixels, message_id, pixel_format, sequence):
        self.slot.buf[:pixels.nbytes] = pixels.tobytes()
        self.sequences[0] = sequence
        return json.dumps({**_header(pixels, message_id, pixel_format), "transport": "shared_memory",
                           "pool": self.name, "slot": 0, "sequence": sequence,
                           "image_bytes": pixels.nbytes}).encode()

    def close(self):
        del self.sequences, self.acknowledged
        for block in (self.control, self.slot):
            block.close()
            block.unlink()


@pytest.fixture
def pool(request):
    pool = _Pool(f"dbtest_{abs(hash(request.node.name)) % 10**8}", 64 * 48 * 3)
    yield pool
    pool.close()


def test_a_shared_memory_notice_is_copied_encoded_and_not_acknowledged(pool):
    topic = _topic(camera_format="new")
    colour = _colour()
    receiver = _receiver(topic)

    receiver.on_message(IMAGE_TOPIC, pool.put(colour, "m3", "bgr8", 7))
    _wait_encoded(topic)

    assert int(pool.acknowledged[0]) == 0    # the analysis services acknowledge, not this one
    image = _decode(image_to_storage(check_for_matching_message(topic, "m3")["image"], "colour_data"))
    assert image.shape == colour.shape


def test_an_overwritten_image_is_ignored_with_a_warning(pool, caplog):
    topic = _topic(camera_format="new", timout=0.2)
    receiver = _receiver(topic)
    notice = pool.put(_colour(), "m4", "bgr8", 7)
    pool.sequences[0] = 8     # the camera reused the slot

    receiver.on_message(IMAGE_TOPIC, notice)

    assert check_for_matching_message(topic, "m4") == {"image": None}
    assert "overwritten" in caplog.text


# ---- config --------------------------------------------------------------------

def test_without_camera_format_a_topic_is_legacy_and_has_no_new_receiver():
    topic = _topic()

    assert topic.camera_format == "legacy" and topic.new_images is None


def test_an_unknown_camera_format_is_refused():
    with pytest.raises(ValueError, match="camera_format"):
        _topic(camera_format="newest")


# ---- units ---------------------------------------------------------------------

SCALE = {"zero": 32768, "mm_per_count": 0.0102}


def _depth_topic():
    return Topic({"mqtt_ip": "unused", "mqtt_port": 0},
                 {"name": "depth_data", "topic": IMAGE_TOPIC, "is_subscribe": False,
                  "is_trigger": False, "timout": 1.0, "camera_format": "new"})


def test_a_depth_image_with_a_scale_carries_it_as_its_units():
    topic = _depth_topic()
    depth = _depth()
    receiver = NewCameraImageReceiverClass(IMAGE_TOPIC, topic.name, topic.image_bytes, topic.queue)

    receiver.on_message(IMAGE_TOPIC, pack_frame({**_header(depth, "m9", "mono16"), "depth_counts": SCALE}, depth.tobytes()))
    _wait_encoded(topic)

    message = check_for_matching_message(topic, "m9")
    assert json.loads(message["depth_data_units"]) == SCALE


def test_an_image_without_a_scale_has_no_units_key():
    topic = _depth_topic()
    depth = _depth()
    receiver = NewCameraImageReceiverClass(IMAGE_TOPIC, topic.name, topic.image_bytes, topic.queue)

    receiver.on_message(IMAGE_TOPIC, pack_frame(_header(depth, "m10", "mono16"), depth.tobytes()))
    _wait_encoded(topic)

    assert "depth_data_units" not in check_for_matching_message(topic, "m10")


@pytest.mark.parametrize("bad", [{"zero": 32768}, "0.0102", {"zero": True, "mm_per_count": 0.01}])
def test_a_malformed_scale_stores_no_units_and_warns(caplog, bad):
    assert units_of({"message_id": "m11", "depth_counts": bad}) is None
    assert "units not stored" in caplog.text
