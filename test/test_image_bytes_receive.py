"""Images sent by camera-service as raw bytes are paired by message_id and stored as the same base64 text."""

import json
from base64 import b64encode

from app.dependencies.image_storage_functions import image_to_storage_text
from app.dependencies.mqtt.binary_image_packet_class import BinaryImagePacketClass
from app.dependencies.mqtt.topic import Topic, check_for_matching_message

STRIPS = (b"\xff\xd8strip-0", b"\xff\xd8strip-1", b"\xff\xd8strip-2")


def _topic():
    return Topic({"mqtt_ip": "unused", "mqtt_port": 0},
                 {"name": "colour_data", "topic": "site/camera/colour_1/image",
                  "is_subscribe": False, "is_trigger": False, "timout": 0.2})


def test_raw_strips_are_stored_as_the_same_text_the_base64_format_carries():
    wire_text = "|".join(b64encode(strip).decode("ascii") for strip in STRIPS)

    stored = image_to_storage_text(STRIPS)

    assert stored == wire_text


def test_base64_text_and_other_values_are_stored_unchanged():
    assert image_to_storage_text("/9j/AAAA|/9j/BBBB") == "/9j/AAAA|/9j/BBBB"
    assert image_to_storage_text(None) is None
    assert image_to_storage_text(12.5) == 12.5


def test_matching_packet_gets_its_bytes_and_stale_packets_never_wait():
    topic = _topic()
    topic.image_bytes.put(BinaryImagePacketClass("uid-new", "default", STRIPS).to_bytes())
    topic.queue.put(json.dumps({"image": True, "message_id": "uid-old"}))   # bytes never came: must not be waited for
    topic.queue.put(json.dumps({"image": True, "message_id": "uid-new"}))

    message = check_for_matching_message(topic, "uid-new")

    assert message["image"] == STRIPS
    assert image_to_storage_text(message["image"]).count("|") == 2
