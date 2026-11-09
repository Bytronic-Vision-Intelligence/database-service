"""wait_in_search: a search waits only for the topics whose data it searches with."""

import json
import sys
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "app"))   # state modules import "dependencies."

from dependencies.mqtt.topic import Topic, discard_waiting  # noqa: E402
from dependencies.state_machine.search_state import SearchState  # noqa: E402

MEASUREMENT = {"depth": 25.0, "perimeter": 700.0, "radius": 110.0, "message_id": "uid-1"}


def _topic(name, timeout_s, **extra):
    return Topic({"mqtt_ip": "unused", "mqtt_port": 0},
                 {"name": name, "topic": f"site/{name}", "is_subscribe": False, "is_trigger": False,
                  "timout": timeout_s, **extra})


class _Machine:
    def __init__(self, subscribers):
        self.blocking_subscribers = subscribers
        self.search_headers = ["depth", "perimeter", "radius"]
        self.database = {"threshold": 2.5}
        self.mqtt_client = SimpleNamespace(publish=lambda topic, payload: None)
        self.service_id = "database_1"
        self.states = []

    def change_state(self, state):
        self.states.append(state)


def _search_with(image_topic):
    measurement = _topic("request_command", 2)
    measurement.queue.put(json.dumps(MEASUREMENT))
    machine = _Machine([measurement, image_topic])
    message = {"database_instruction": "search_database", "message_id": "uid-1",
               "database_name": "test_database", "database_table": "test_table"}
    started = time.monotonic()
    SearchState(machine, message).tick()
    return time.monotonic() - started


def test_by_default_a_search_waits_for_every_blocking_topic():
    elapsed_s = _search_with(_topic("colour_data", 0.3))

    assert elapsed_s >= 0.3


def test_a_search_does_not_wait_for_a_topic_marked_not_for_search():
    elapsed_s = _search_with(_topic("colour_data", 5, wait_in_search=False))

    assert elapsed_s < 1


def test_a_search_drops_queued_data_it_does_not_use():
    images = _topic("colour_data", 5, wait_in_search=False)
    for n in range(3):
        images.queue.put(json.dumps({"image": True, "message_id": f"old-{n}"}))

    _search_with(images)

    assert images.queue.empty()


def test_wait_in_search_must_be_true_or_false():
    with pytest.raises(ValueError, match="wait_in_search for topic colour_data must be true or false"):
        _topic("colour_data", 1, wait_in_search="no")


def test_discard_waiting_reports_how_many_it_dropped():
    images = _topic("colour_data", 1)
    images.queue.put("a")
    images.queue.put("b")

    assert discard_waiting(images) == 2
    assert discard_waiting(images) == 0
