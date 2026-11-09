"""Images are stored as raw bytes (the binary packet they travel in) and published as bytes."""

import json
from base64 import b64encode

from app.dependencies.image_storage_functions import image_to_storage
from app.dependencies.mqtt.binary_image_packet_class import BinaryImagePacketClass
from app.dependencies.mqtt.binary_publish_functions import image_packet_for, publish_with_image_bytes
from app.dependencies.mqtt.topic import Topic, check_for_matching_message

STRIPS = (b"\xff\xd8strip-0", b"\xff\xd8strip-1", b"\xff\xd8strip-2")
TOPIC = "site/database/search/matching_sku/0"


class _RecordingClient:
    def __init__(self):
        self.published = []

    def publish(self, topic, payload):
        self.published.append((topic, payload))


def _topic():
    return Topic({"mqtt_ip": "unused", "mqtt_port": 0},
                 {"name": "colour_data", "topic": "site/camera/colour_1/image",
                  "is_subscribe": False, "is_trigger": False, "timout": 0.2})


# ---- storage -------------------------------------------------------------------

def test_raw_strips_are_stored_as_a_binary_packet_with_no_message_id():
    stored = image_to_storage(STRIPS, "colour_data")

    assert BinaryImagePacketClass.from_bytes(stored) == BinaryImagePacketClass(None, "colour_data", STRIPS)


def test_base64_text_is_decoded_once_and_stored_the_same_way():
    text = "|".join(b64encode(strip).decode("ascii") for strip in STRIPS)

    stored = image_to_storage(text, "colour_data")

    assert stored == image_to_storage(STRIPS, "colour_data")


def test_raw_bytes_are_a_quarter_smaller_than_the_base64_text():
    strips = (bytes(range(256)) * 4000,)
    text = b64encode(strips[0]).decode("ascii")

    stored = image_to_storage(strips, "colour_data")

    assert len(stored) < 0.76 * len(text)


def test_values_that_are_not_images_are_stored_unchanged():
    assert image_to_storage(None, "colour_data") is None
    assert image_to_storage(12.5, "depth") == 12.5
    assert image_to_storage("not base64 !!", "sku") == "not base64 !!"


def test_an_already_stored_image_is_kept_as_it_is():
    stored = image_to_storage(STRIPS, "colour_data")

    assert image_to_storage(stored, "colour_data") == stored


# ---- receiving -----------------------------------------------------------------

def test_matching_packet_gets_its_bytes_and_stale_packets_never_wait():
    topic = _topic()
    topic.image_bytes.put(BinaryImagePacketClass("uid-new", "default", STRIPS).to_bytes())
    stale = {"image": True, "image_id": "default", "message_id": "uid-old", "bytes_keys": ["image"]}
    topic.queue.put(json.dumps(stale))   # its bytes never came: must not be waited for
    topic.queue.put(json.dumps({**stale, "message_id": "uid-new"}))

    message = check_for_matching_message(topic, "uid-new")

    assert message["image"] == STRIPS


# ---- publishing ------------------------------------------------------------------

def test_stored_image_goes_out_as_bytes_restamped_with_the_press():
    client = _RecordingClient()
    payload = {"packet_number": 0, "sku": "105", "colour_data": image_to_storage(STRIPS, "colour_data"),
               "message_id": "press-1"}

    publish_with_image_bytes(client, TOPIC, payload)

    (bytes_topic, wire), (json_topic, sent) = client.published
    assert bytes_topic == TOPIC + "/bytes"
    assert BinaryImagePacketClass.from_bytes(wire) == BinaryImagePacketClass("press-1", "colour_data", STRIPS)
    assert json_topic == TOPIC
    assert sent == {"packet_number": 0, "sku": "105", "colour_data": True, "message_id": "press-1",
                    "bytes_keys": ["colour_data"]}
    assert json.dumps(sent)


def test_a_row_still_holding_base64_text_goes_out_unchanged():
    client = _RecordingClient()
    payload = {"packet_number": 0, "colour_data": "/9j/AAAA", "message_id": "press-1"}

    publish_with_image_bytes(client, TOPIC, dict(payload))

    assert client.published == [(TOPIC, payload)]


def test_an_unreadable_stored_image_is_not_sent_as_bytes():
    assert image_packet_for(b"BIMG\x01broken", "press-1", "colour_data") is None
