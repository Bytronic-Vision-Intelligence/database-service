'''edit_row (story DB-31): an admin corrects a stored part's editable columns, and nothing else.'''
import json
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "app"))   # state modules import "dependencies."

from dependencies.database_actions.sqlite_database_actions import SqliteDatabaseActions  # noqa: E402
from dependencies.edit_row import parse_editable_columns  # noqa: E402
from dependencies.state_machine.edit_state import EditState  # noqa: E402
from dependencies.state_machine.idle_state import IdleState  # noqa: E402

ROWS = [("id-1", "TBD", "plate", 24.0, b"jpeg-1"), ("id-2", "TBD-2", "bowl", 26.0, b"jpeg-2")]


@pytest.fixture
def table():
    actions = SqliteDatabaseActions(":memory:")
    actions.connection.execute("CREATE TABLE test_table (id TEXT, sku TEXT, description TEXT, depth REAL, "
                               "colour_data BLOB)")
    actions.connection.executemany("INSERT INTO test_table VALUES (?, ?, ?, ?, ?)", ROWS)
    actions.connection.commit()
    actions.set_database_map("test_table")
    return actions


class _Machine:
    def __init__(self, database, editable=None):
        self.database = {"test_db": database}
        self.editable_columns = {"test_table": ["sku"]} if editable is None else editable
        self.edit_status = SimpleNamespace(topic="project/database/database_1/edit_status")
        self.published = []
        self.mqtt_client = SimpleNamespace(
            publish=lambda topic, payload: self.published.append((topic, json.loads(payload))), is_connected=True)
        self.next = []
        self.change_state = self.next.append


def ask(machine, row_id="id-1", fields=None, table="test_table"):
    message = {"database_instruction": "edit_row", "database_name": "test_db", "database_table": table,
               "id": row_id, "fields": {"sku": "NEW"} if fields is None else fields, "message_id": "m1"}
    EditState(machine, message).tick()
    topic, reply = machine.published[-1]
    assert topic == "project/database/database_1/edit_status"
    assert reply["message_id"] == "m1" and isinstance(reply["text"], str)
    assert isinstance(machine.next[-1], IdleState)
    return reply


def all_rows(table):
    return table.connection.execute("SELECT id, sku, description, depth, colour_data FROM test_table "
                                    "ORDER BY id").fetchall()


def test_a_table_without_editable_columns_allows_no_edits(table):
    reply = ask(_Machine(table, editable={}))
    assert reply["ok"] is False and "allows no edits" in reply["text"]
    assert all_rows(table) == ROWS


def test_an_editable_column_of_an_existing_row_is_changed_and_nothing_else(table):
    reply = ask(_Machine(table))
    assert reply == {"message_id": "m1", "ok": True, "text": "Saved: sku = NEW"}
    assert all_rows(table) == [("id-1", "NEW", "plate", 24.0, b"jpeg-1"), ROWS[1]]


@pytest.mark.parametrize("fields", [{"description": "Blue"}, {"id": "id-9"}, {"sku": "NEW", "depth": "1"}])
def test_a_column_that_is_not_editable_is_refused_by_name(table, fields):
    reply = ask(_Machine(table), fields=fields)
    refused = [column for column in fields if column != "sku"]
    assert reply["ok"] is False and all(column in reply["text"] for column in refused)
    assert all_rows(table) == ROWS


def test_a_name_another_part_already_has_is_refused(table):
    reply = ask(_Machine(table), fields={"sku": "TBD-2"})
    assert reply["ok"] is False and "already taken" in reply["text"]
    assert all_rows(table) == ROWS


def test_keeping_the_rows_own_name_is_not_a_clash(table):
    assert ask(_Machine(table), fields={"sku": "TBD"})["ok"] is True


def test_a_row_that_does_not_exist_is_refused_and_nothing_is_written(table):
    reply = ask(_Machine(table), row_id="id-9")
    assert reply["ok"] is False and "No row id-9" in reply["text"]
    assert all_rows(table) == ROWS


@pytest.mark.parametrize("fields", [{}, {"sku": ""}, {"sku": "   "}, {"sku": 5}, "NEW", None])
def test_an_empty_or_wrong_change_is_refused(table, fields):
    machine = _Machine(table)
    message = {"database_instruction": "edit_row", "database_name": "test_db", "database_table": "test_table",
               "id": "id-1", "fields": fields, "message_id": "m1"}
    EditState(machine, message).tick()
    assert machine.published[-1][1]["ok"] is False
    assert all_rows(table) == ROWS


def test_an_unknown_database_or_table_is_refused_without_stopping_the_service(table):
    machine = _Machine(table, editable={"test_table": ["sku"], "bad table": ["sku"]})
    assert ask(machine, table="other_table")["ok"] is False
    assert ask(machine, table="bad table")["ok"] is False   # not a plain name: the database refuses it
    machine.database = {}
    assert ask(machine)["ok"] is False
    assert all_rows(table) == ROWS


def test_editable_columns_are_read_per_table_at_start_up():
    tables = [{"database_table": "test_table", "editable_columns": ["sku"]}, {"database_table": "results"}]
    assert parse_editable_columns(tables) == {"test_table": ["sku"]}
    assert parse_editable_columns([]) == {}


@pytest.mark.parametrize("columns", ["sku", [1], [""], ["id"], ["ID", "sku"]])
def test_bad_editable_columns_are_refused_at_start_up(columns):
    with pytest.raises(ValueError, match="editable_columns"):
        parse_editable_columns([{"database_table": "test_table", "editable_columns": columns}])


def test_the_idle_state_hands_edit_row_to_the_edit_state(monkeypatch):
    import dependencies.state_machine.idle_state as idle_state

    message = {"database_instruction": "edit_row", "id": "id-1", "fields": {"sku": "NEW"}, "message_id": "m1"}
    monkeypatch.setattr(idle_state, "check_for_messages", lambda topic: dict(message))
    machine = SimpleNamespace(ui_request=None, mqtt_client=SimpleNamespace(is_connected=True), next=[])
    machine.change_state = machine.next.append
    IdleState(machine).tick()
    assert len(machine.next) == 1 and isinstance(machine.next[0], EditState)


def test_a_name_clash_is_found_whatever_the_columns_case():
    actions = SqliteDatabaseActions(":memory:")
    actions.connection.execute("CREATE TABLE t (id INTEGER, Sku TEXT)")
    actions.connection.executemany("INSERT INTO t VALUES (?, ?)", [(1, "A"), (2, "B")])
    actions.connection.commit()
    machine = _Machine(actions, editable={"t": ["Sku"]})
    reply = ask(machine, row_id=1, fields={"Sku": "B"}, table="t")
    assert reply["ok"] is False and "already taken" in reply["text"]
    assert actions.connection.execute("SELECT Sku FROM t ORDER BY id").fetchall() == [("A",), ("B",)]


def test_a_failed_update_is_rolled_back(table, monkeypatch):
    table.connection.execute("CREATE UNIQUE INDEX one_name ON test_table (description)")
    with pytest.raises(Exception):
        table.edit_row("test_table", "id-1", {"description": "bowl"})   # rows 1 and 2 would share it
    assert not table.connection.in_transaction
    assert all_rows(table) == ROWS
