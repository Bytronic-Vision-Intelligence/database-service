"""Receiving images sent as raw bytes (camera-service publish_bytes, database and matching packets).

The bytes arrive on <topic>/bytes; the JSON packet follows with each image field true/false
and bytes_keys naming them. The same file is copied into every service that receives images.
"""

import logging
import threading
import time

from app.dependencies.mqtt.binary_image_packet_class import BinaryImagePacketClass
from app.dependencies.mqtt.image_bytes_store_class import ImageBytesStoreClass, bytes_topic_for

TOPIC = "site/camera/colour_1/image"


def _wire(message_id, image_id="default", strips=(b"\xff\xd8top", b"\xff\xd8bottom")):
    return BinaryImagePacketClass(message_id=message_id, image_id=image_id, strips=tuple(strips)).to_bytes()


def _camera_packet(message_id, flag=True):
    return {"image": flag, "image_id": "default", "message_id": message_id, "bytes_keys": ["image"]}


def test_bytes_topic_sits_under_the_image_topic():
    assert bytes_topic_for(TOPIC) == TOPIC + "/bytes"


def test_a_multi_level_wildcard_topic_gets_no_bytes_topic():
    assert bytes_topic_for("site/#") is None


def test_camera_packet_flagged_true_gets_the_strips_for_its_message_id():
    store = ImageBytesStoreClass()
    store.put(_wire("uid-1"))

    message = store.attach(_camera_packet("uid-1"), TOPIC, 0.1)

    assert message["image"] == (b"\xff\xd8top", b"\xff\xd8bottom")
    assert "bytes_keys" not in message


def test_camera_trial_packet_without_bytes_keys_still_gets_its_strips():
    store = ImageBytesStoreClass()
    store.put(_wire("uid-1"))

    message = store.attach({"image": True, "image_id": "default", "message_id": "uid-1"}, TOPIC, 0.1)

    assert message["image"][0] == b"\xff\xd8top"


def test_every_listed_field_gets_its_own_image():
    store = ImageBytesStoreClass()
    store.put(_wire("uid-1", "colour_data", (b"\xff\xd8colour",)))
    store.put(_wire("uid-1", "depth_data", (b"\x89PNGdepth",)))
    packet = {"colour_data": True, "depth_data": True, "sku": "105", "message_id": "uid-1",
              "bytes_keys": ["colour_data", "depth_data"]}

    message = store.attach(packet, TOPIC, 0.1)

    assert message["colour_data"] == (b"\xff\xd8colour",)
    assert message["depth_data"] == (b"\x89PNGdepth",)
    assert message["sku"] == "105"


def test_a_true_field_not_listed_in_bytes_keys_is_left_alone():
    store = ImageBytesStoreClass()

    message = store.attach({"uid_match": True, "message_id": "uid-1", "bytes_keys": []}, TOPIC, 0.01)

    assert message["uid_match"] is True


def test_bytes_that_arrive_after_the_packet_are_waited_for():
    store = ImageBytesStoreClass()
    threading.Timer(0.05, store.put, args=(_wire("uid-1"),)).start()

    message = store.attach(_camera_packet("uid-1"), TOPIC, 2)

    assert message["image"][0] == b"\xff\xd8top"


def test_bytes_for_another_message_id_are_not_used(caplog):
    store = ImageBytesStoreClass()
    store.put(_wire("uid-old"))
    started = time.monotonic()

    message = store.attach(_camera_packet("uid-new"), TOPIC, 0.05)

    assert message["image"] is None
    assert time.monotonic() - started >= 0.05
    assert "No image bytes for uid-new" in caplog.text


def test_packet_flagged_false_has_no_image_and_does_not_wait(caplog):
    store = ImageBytesStoreClass()
    started = time.monotonic()

    message = store.attach(_camera_packet("uid-1", flag=False), TOPIC, 5)

    assert message["image"] is None
    assert time.monotonic() - started < 1
    assert "could not publish image for uid-1" in caplog.text


def test_base64_text_packets_pass_through_unchanged():
    store = ImageBytesStoreClass()
    message = {"image": "/9j/AAAA|/9j/BBBB", "message_id": "uid-1"}

    assert store.attach(dict(message), TOPIC, 0.01) == message


def test_messages_without_an_image_flag_pass_through_unchanged():
    store = ImageBytesStoreClass()

    assert store.attach({"command": "run"}, TOPIC, 0.01) == {"command": "run"}
    assert store.attach(["not", "a", "dict"], TOPIC, 0.01) == ["not", "a", "dict"]


def test_only_the_newest_packets_are_kept():
    store = ImageBytesStoreClass(keep_packets=2)
    for message_id in ("uid-1", "uid-2", "uid-3"):
        store.put(_wire(message_id))

    oldest = store.take("uid-1", "default", 0.01)
    newest = store.take("uid-3", "default", 0.01)

    assert oldest is None
    assert newest.message_id == "uid-3"


def test_a_packet_is_used_once():
    store = ImageBytesStoreClass()
    store.put(_wire("uid-1"))

    first = store.take("uid-1", "default", 0.01)
    second = store.take("uid-1", "default", 0.01)

    assert first is not None
    assert second is None


def test_an_unreadable_bytes_packet_is_skipped_with_a_warning(caplog):
    caplog.set_level(logging.WARNING)
    store = ImageBytesStoreClass()

    store.put(b"\xff\xd8 not a packet")

    assert "Unreadable image bytes packet" in caplog.text
    assert store.take(None, "default", 0.01) is None


def test_a_payload_the_client_decoded_to_text_is_still_accepted():
    store = ImageBytesStoreClass()
    wire = BinaryImagePacketClass("uid-1", "default", (b"plain ascii",)).to_bytes()

    store.put(wire.decode("utf-8"))   # mqtt_client hands over str when the bytes happen to be UTF-8

    assert store.take("uid-1", "default", 0.01).strips == (b"plain ascii",)
