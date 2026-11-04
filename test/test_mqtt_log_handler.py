"""MqttLogHandlerClass: a service's own log records published on <project>/<service>/<service_id>/logs."""

import logging

import pytest

from app.dependencies.mqtt_log_handler_class import MqttLogHandlerClass

TOPIC = "churchill/database/database_1/logs"


@pytest.fixture
def published():
    return []


@pytest.fixture
def service_logger(published):
    handler = MqttLogHandlerClass(lambda topic, payload: published.append((topic, payload)),
                                  TOPIC, "database", "database_1", "WARNING")
    log = logging.getLogger("dependencies.state_machine.search_state")
    log.addHandler(handler)
    log.setLevel(logging.DEBUG)
    yield log
    log.removeHandler(handler)


def test_a_warning_is_published_on_the_services_logs_topic(service_logger, published):
    service_logger.error("Search for instruction %s skipped: no %s received", "uid-7", "depth")

    assert len(published) == 1
    topic, payload = published[0]
    assert topic == TOPIC
    assert payload["level"] == "ERROR"
    assert payload["message"] == "Search for instruction uid-7 skipped: no depth received"
    assert payload["text"] == "ERROR: Search for instruction uid-7 skipped: no depth received"
    assert (payload["service"], payload["service_id"]) == ("database", "database_1")
    assert payload["logger"] == "dependencies.state_machine.search_state"


def test_records_below_the_mqtt_level_are_not_published(service_logger, published):
    service_logger.info("Entering %s", "Idle State")

    assert published == []


def test_the_mqtt_clients_own_records_are_never_published(published):
    handler = MqttLogHandlerClass(lambda topic, payload: published.append(payload), TOPIC, "database", "database_1", "DEBUG")
    record = logging.LogRecord("mqtt_client.client", logging.ERROR, __file__, 1, "Publish failed", None, None)

    handler.emit(record)

    assert published == []


def test_a_failed_publish_is_dropped_without_raising():
    def broken(topic, payload):
        raise ConnectionError("Client is not connected")
    handler = MqttLogHandlerClass(broken, TOPIC, "database", "database_1", "WARNING")
    record = logging.LogRecord("x", logging.ERROR, __file__, 1, "disk full", None, None)

    handler.emit(record)

    assert handler.dropped_count == 1


def test_a_record_logged_while_publishing_is_not_published_again(published):
    inner = logging.getLogger("test.reentrant")

    def publish_that_logs(topic, payload):
        inner.error("broker slow")              # e.g. a library logging from inside publish
        published.append(payload["message"])
    handler = MqttLogHandlerClass(publish_that_logs, TOPIC, "database", "database_1", "WARNING")
    inner.addHandler(handler)

    inner.error("disk full")

    inner.removeHandler(handler)
    assert published == ["disk full"]


def test_an_exception_is_summarised_in_the_message(service_logger, published):
    try:
        raise KeyError("depth")
    except KeyError:
        service_logger.exception("Search failed")

    assert published[0][1]["message"] == "Search failed (KeyError: 'depth')"


def test_without_mqtt_level_nothing_is_set_up():
    config = {"mqtt": {"mqtt_ip": "localhost", "mqtt_port": 1883}, "logging": {"level": "INFO"}}

    assert MqttLogHandlerClass.from_config(config, "database") is None


def test_an_unreachable_broker_disables_log_publishing_without_stopping_the_service(caplog):
    config = {"project": "churchill", "service_id": "database_1",
              "mqtt": {"mqtt_ip": "127.0.0.1", "mqtt_port": 1}, "logging": {"mqtt_level": "WARNING"}}
    caplog.set_level(logging.WARNING)

    handler = MqttLogHandlerClass.from_config(config, "database")

    assert handler is None
    assert "Log publishing disabled" in caplog.text
