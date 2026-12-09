"""reference_scans (story CH-REF-01a): Add New Part stores the mean of three agreeing scans, not one scan.

9 Dec 2026: 10 of 80 single-scan references had been captured with the plate past the edge of the depth region
(perimeters 23-88 mm short), and three-scan means cut the median height error on trial A from 0.23 to 0.14 mm.
Three scans of parts 9, WH EVB9 and WHVM EVB9 disagreed by 55 mm in perimeter (a low rim seen or missed), so a
mixed three is refused, never averaged."""

import json
import sqlite3
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "app"))   # state modules import "dependencies."

from dependencies.reference_scans import (  # noqa: E402
    ReferenceScans, backup_replaced_row, parse_reference_scans)
from dependencies.database_actions.sqlite_database_actions import SqliteDatabaseActions  # noqa: E402

SETTINGS = parse_reference_scans(True)


def scan(depth=25.0, perimeter=900.0, radius=143.0, sku="78", **extra):
    return {"sku": sku, "description": "plate", "depth": depth, "perimeter": perimeter, "radius": radius,
            "colour_data": f"colour {depth}", "depth_data": f"depth {depth}", "depth_profile": f"[{depth}]",
            "message_id": f"m{depth}", **extra}


def take(scans, collector=None, now=0.0):
    collector = collector or ReferenceScans(SETTINGS)
    outcomes = [collector.add(s, now + n) for n, s in enumerate(scans)]
    return collector, outcomes


# --- settings ----------------------------------------------------------------------------------------------

@pytest.mark.parametrize("setting", [None, False])
def test_off_unless_configured(setting):
    assert parse_reference_scans(setting) is None


def test_true_takes_the_defaults():
    assert SETTINGS == {"count": 3, "max_depth_mm": 0.5, "max_perimeter_pct": 1.0, "timeout_s": 600}


@pytest.mark.parametrize("bad", ["on", 3, {"scans": 3}, {"count": 1}, {"count": 2.5}, {"count": True},
                                 {"max_depth_mm": 0}, {"max_perimeter_pct": -1}, {"timeout_s": 0},
                                 {"max_depth_mm": "0.5"}])
def test_bad_settings_are_refused_at_start_up(bad):
    with pytest.raises(ValueError, match="reference_scans"):
        parse_reference_scans(bad)


# --- collecting ---------------------------------------------------------------------------------------------

def test_each_scan_before_the_last_asks_for_the_next():
    _, outcomes = take([scan(25.0), scan(25.2)])
    assert [(o["status"], o["scan"], o["of"]) for o in outcomes] == [("scan_accepted", 1, 3), ("scan_accepted", 2, 3)]
    assert all(o["store"] is None for o in outcomes)
    assert "Scan 1 of 3" in outcomes[0]["text"] and "lift the plate" in outcomes[0]["text"]


def test_three_agreeing_scans_store_their_means():
    collector, outcomes = take([scan(25.0, 900.0, 143.0), scan(25.3, 903.0, 143.6), scan(25.15, 906.0, 143.3)])
    last = outcomes[-1]
    assert last["status"] == "ready" and last["scan"] == 3
    stored = last["store"]
    assert stored["depth"] == pytest.approx(25.15) and stored["perimeter"] == pytest.approx(903.0)
    assert stored["radius"] == pytest.approx(143.3)
    assert collector.scans == []                          # a new part starts from scan 1


def test_images_and_profile_come_from_the_scan_nearest_the_mean():
    _, outcomes = take([scan(25.0, 900.0), scan(25.3, 906.0), scan(25.14, 903.2)])
    stored = outcomes[-1]["store"]
    assert stored["colour_data"] == "colour 25.14" and stored["depth_data"] == "depth 25.14"
    assert stored["depth_profile"] == "[25.14]"


def test_the_last_scans_name_and_description_are_stored():
    _, outcomes = take([scan(25.0), scan(25.1), scan(25.2, description="plate, rim")])
    assert outcomes[-1]["store"]["description"] == "plate, rim"


def test_scans_whose_heights_disagree_store_nothing_and_start_again():
    collector, outcomes = take([scan(25.0), scan(25.2), scan(25.6)])
    last = outcomes[-1]
    assert last["status"] == "scans_disagree" and last["store"] is None
    assert "0.60 mm" in last["text"] and "scan the part 3 times again" in last["text"]
    assert collector.scans == []


def test_scans_whose_perimeters_disagree_store_nothing():
    # part 9 on 9 Dec: about 880 mm with the rim missed, 935 mm with it seen
    _, outcomes = take([scan(25.0, 880.0), scan(25.0, 935.0), scan(25.0, 882.0)])
    assert outcomes[-1]["status"] == "scans_disagree" and "6.1 %" in outcomes[-1]["text"]


def test_agreement_limits_are_inclusive():
    _, outcomes = take([scan(25.0, 900.0), scan(25.5, 909.0), scan(25.25, 904.5)])
    assert outcomes[-1]["status"] == "ready"               # 0.50 mm and exactly 1.0 % of the mean


def test_a_scan_cut_at_the_edge_is_refused_and_not_counted():
    collector, outcomes = take([scan(25.0), scan(24.0, outline_at_edge=True, edge_sides=["right"])])
    assert outcomes[1]["status"] == "scan_at_edge" and outcomes[1]["scan"] == 1
    assert "centre it on the target" in outcomes[1]["text"]
    assert len(collector.scans) == 1


def test_a_scan_without_measurements_is_refused_and_not_counted():
    collector, outcomes = take([scan(25.0), {"sku": "78", "image": None}])
    assert outcomes[1]["status"] == "no_measurement" and len(collector.scans) == 1


def test_another_sku_discards_the_scans_so_far():
    collector, outcomes = take([scan(25.0), scan(25.1), scan(30.0, sku="85")])
    assert outcomes[-1]["status"] == "scan_accepted" and outcomes[-1]["scan"] == 1
    assert [s["sku"] for s in collector.scans] == ["85"]


def test_scans_older_than_the_timeout_are_discarded():
    collector = ReferenceScans(SETTINGS)
    collector.add(scan(25.0), 0.0)
    collector.add(scan(25.1), 100.0)
    outcome = collector.add(scan(25.2), 701.0)
    assert outcome["scan"] == 1 and len(collector.scans) == 1


def test_cancel_discards_the_scans_so_far():
    collector, _ = take([scan(25.0), scan(25.1)])
    collector.cancel()
    assert collector.scans == []


# --- replacing a stored part --------------------------------------------------------------------------------

@pytest.fixture
def database():
    actions = SqliteDatabaseActions(":memory:")
    actions.connection.execute("CREATE TABLE sku_table (id TEXT, sku TEXT, depth REAL, perimeter REAL)")
    actions.connection.execute("INSERT INTO sku_table VALUES ('a', '78', 24.9, 840.0)")
    actions.connection.execute("INSERT INTO sku_table VALUES ('b', '85', 25.2, 950.0)")
    actions.set_database_map("sku_table")
    return actions


def test_the_replaced_row_is_kept_with_its_time(database):
    backup_replaced_row(database, "sku_table", "78", "2026-12-09 17:00:00")
    rows = database.connection.execute("SELECT * FROM sku_table_replaced").fetchall()
    assert rows == [("a", "78", 24.9, 840.0, "2026-12-09 17:00:00")]


def test_backups_accumulate(database):
    backup_replaced_row(database, "sku_table", "78", "t1")
    backup_replaced_row(database, "sku_table", "78", "t2")
    assert [r[-1] for r in database.connection.execute("SELECT * FROM sku_table_replaced")] == ["t1", "t2"]


def test_a_bad_table_name_is_refused(database):
    with pytest.raises(ValueError):
        backup_replaced_row(database, "sku_table; DROP TABLE x", "78", "t")


# --- through the state, one press at a time -----------------------------------------------------------------

import dependencies.state_machine.reference_scan_state as reference_scan_state  # noqa: E402
from dependencies.state_machine.idle_state import IdleState  # noqa: E402

HEADERS = ["id", "sku", "description", "depth", "perimeter", "radius", "colour_data", "date_added"]


class _Machine:
    def __init__(self, database, settings=SETTINGS, status_topic=True):
        self.database = {"test_db": database}
        self.headers = HEADERS
        self.blocking_subscribers = [SimpleNamespace(name="sku_data"), SimpleNamespace(name="colour_data")]
        self.reference_scans = ReferenceScans(settings) if settings else None
        self.reference_status = SimpleNamespace(topic="db/reference_status") if status_topic else None
        self.published = []
        self.mqtt_client = SimpleNamespace(publish=lambda topic, payload: self.published.append(json.loads(payload)),
                                           is_connected=True)
        self.next = []
        self.change_state = self.next.append


@pytest.fixture
def table():
    actions = SqliteDatabaseActions(":memory:")
    actions.connection.execute("CREATE TABLE sku_table (id TEXT, sku TEXT, description TEXT, depth REAL, "
                               "perimeter REAL, radius REAL, colour_data BLOB, date_added TEXT)")
    actions.connection.execute("INSERT INTO sku_table VALUES ('old', '85', 'old', 24.0, 850.0, 135.0, x'00', 't0')")
    actions.set_database_map("sku_table")
    return actions


def press(machine, monkeypatch, depth, perimeter=900.0, sku="78", **measured):
    data = {"sku_data": {"depth": depth, "perimeter": perimeter, "radius": 143.0, **measured},
            "colour_data": {"image": b"jpeg"}}
    monkeypatch.setattr(reference_scan_state, "check_for_matching_message",
                        lambda subscriber, message_id: dict(data[subscriber.name]))
    message = {"database_instruction": "update_sku", "database_name": "test_db", "database_table": "sku_table",
               "sku": sku, "description": "plate", "message_id": f"p{depth}"}
    reference_scan_state.ReferenceScanState(machine, message).tick()
    return machine.published[-1]


def rows(table, sku):
    return table.connection.execute("SELECT sku, depth, perimeter FROM sku_table WHERE sku = ?", (sku,)).fetchall()


def test_three_presses_add_one_part_with_the_means(table, monkeypatch):
    machine = _Machine(table)
    statuses = [press(machine, monkeypatch, d)["status"] for d in (25.0, 25.2, 25.1)]
    assert statuses == ["scan_accepted", "scan_accepted", "stored"]
    assert rows(table, "78") == [("78", pytest.approx(25.1), pytest.approx(900.0))]
    assert machine.published[0] == {"message_id": "p25.0", "sku": "78", "status": "scan_accepted", "scan": 1,
                                    "of": 3, "text": "Scan 1 of 3 taken: lift the plate, put it back on the "
                                                     "target and press Confirm again"}
    assert all(type(state).__name__ == "IdleState" for state in machine.next)


def test_nothing_is_stored_before_the_last_scan(table, monkeypatch):
    machine = _Machine(table)
    press(machine, monkeypatch, 25.0)
    press(machine, monkeypatch, 25.2)
    assert rows(table, "78") == []


def test_disagreeing_presses_store_nothing(table, monkeypatch):
    machine = _Machine(table)
    for d in (25.0, 25.2, 25.9):
        status = press(machine, monkeypatch, d)
    assert status["status"] == "scans_disagree" and rows(table, "78") == []


def test_a_cut_outline_press_does_not_count(table, monkeypatch):
    machine = _Machine(table)
    press(machine, monkeypatch, 25.0)
    status = press(machine, monkeypatch, 24.0, perimeter=800.0, outline_at_edge=True, edge_sides=["right"])
    assert status["status"] == "scan_at_edge" and status["scan"] == 1


def test_a_stored_part_is_replaced_and_its_old_row_kept(table, monkeypatch):
    machine = _Machine(table)
    for d in (25.0, 25.2, 25.1):
        status = press(machine, monkeypatch, d, perimeter=950.0, sku="85")
    assert status["status"] == "stored"
    assert rows(table, "85") == [("85", pytest.approx(25.1), pytest.approx(950.0))]
    kept = table.connection.execute("SELECT sku, depth, perimeter, replaced_at FROM sku_table_replaced").fetchall()
    assert kept[0][:3] == ("85", 24.0, 850.0) and kept[0][3]


def test_a_failed_backup_does_not_replace(table, monkeypatch):
    machine = _Machine(table)
    monkeypatch.setattr(reference_scan_state, "backup_replaced_row",
                        lambda *args: (_ for _ in ()).throw(ConnectionError("disk full")))
    for d in (25.0, 25.2, 25.1):
        status = press(machine, monkeypatch, d, perimeter=950.0, sku="85")
    assert status["status"] == "store_failed"
    assert rows(table, "85") == [("85", 24.0, 850.0)]


def test_without_a_status_topic_nothing_is_published(table, monkeypatch):
    machine = _Machine(table, status_topic=False)
    data = {"sku_data": {"depth": 25.0, "perimeter": 900.0, "radius": 143.0}, "colour_data": {"image": b"x"}}
    monkeypatch.setattr(reference_scan_state, "check_for_matching_message", lambda s, m: dict(data[s.name]))
    reference_scan_state.ReferenceScanState(machine, {"sku": "78", "message_id": "p"}).tick()
    assert machine.published == [] and len(machine.reference_scans.scans) == 1


def _idle_with(machine, monkeypatch, message):
    import dependencies.state_machine.idle_state as idle_state
    monkeypatch.setattr(idle_state, "check_for_messages", lambda topic: message)
    machine.ui_request = None
    IdleState(machine).tick()


@pytest.mark.parametrize("instruction", ["update_sku", "write_database"])
def test_add_new_part_goes_to_the_scan_state_when_on(table, monkeypatch, instruction):
    machine = _Machine(table)
    _idle_with(machine, monkeypatch, {"database_instruction": instruction, "sku": "78"})
    assert type(machine.next[0]).__name__ == "ReferenceScanState"


def test_add_new_part_is_unchanged_when_off(table, monkeypatch):
    machine = _Machine(table, settings=None)
    _idle_with(machine, monkeypatch, {"database_instruction": "update_sku", "sku": "78"})
    assert type(machine.next[0]).__name__ == "UpdateState"


def test_cancel_discards_the_scans(table, monkeypatch):
    machine = _Machine(table)
    press(machine, monkeypatch, 25.0)
    _idle_with(machine, monkeypatch, {"database_instruction": "cancel_reference_scans"})
    assert machine.reference_scans.scans == []
