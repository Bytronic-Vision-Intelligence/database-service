"""result_columns: a search reads and returns only the columns its results need."""

import sqlite3
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "app"))   # state modules import "dependencies."

from dependencies.database_actions.sqlite_database_actions import SqliteDatabaseActions  # noqa: E402
from dependencies.state_machine.database_state_machine import DatabaseStateMachine  # noqa: E402

COLUMNS = ["id", "depth", "perimeter", "radius", "depth_data", "colour_data", "sku"]
SEARCHED = ["depth", "perimeter", "radius"]
TOLERANCES = {"depth": {"absolute": 2}, "perimeter": {"percent": 2.5}, "radius": {"percent": 2.5}}


@pytest.fixture
def db():
    actions = SqliteDatabaseActions(":memory:")
    actions.connection.execute(
        "CREATE TABLE sku_table (id TEXT, depth REAL, perimeter REAL, radius REAL, "
        "depth_data BLOB, colour_data BLOB, sku TEXT)")
    for n in range(12):
        actions.connection.execute("INSERT INTO sku_table VALUES (?, ?, ?, ?, ?, ?, ?)",
                                   (f"id{n}", 20 + n * 0.1, 400.0, 60.0, b"depth" * 10, b"colour" * 10, f"sku{n}"))
    actions.set_database_map("sku_table")
    return actions


def _search(db, result_columns=None, max_results=8):
    terms = {"depth": 20.0, "perimeter": 400.0, "radius": 60.0}
    return db.search("sku_table", terms, SEARCHED, TOLERANCES, max_results, result_columns)


def test_every_column_is_returned_by_default(db):
    results = _search(db)

    assert list(results[0]) == COLUMNS


def test_result_columns_leave_the_other_columns_out(db):
    wanted = ["id", "depth", "perimeter", "radius", "colour_data", "sku"]

    results = _search(db, wanted)

    assert list(results[0]) == wanted
    assert results[0]["colour_data"] == b"colour" * 10


def test_result_columns_keep_the_nearest_first_order_and_limit(db):
    full = _search(db)
    narrow = _search(db, ["sku"])

    assert [r["sku"] for r in narrow.values()] == [r["sku"] for r in full.values()]
    assert len(narrow) == 8


def test_result_columns_work_without_a_limit(db):
    results = _search(db, ["sku", "depth"], max_results=None)

    assert len(results) == 12
    assert list(results[0]) == ["sku", "depth"]


def test_the_select_list_names_only_the_result_columns(db):
    query, _ = db._construct_fuzzy_search_query(
        {"depth": 20.0, "perimeter": 400.0, "radius": 60.0}, "sku_table", TOLERANCES, SEARCHED, 8, ["id", "sku"])

    assert query.count("SELECT id, sku") == 1
    assert "SELECT *" not in query


def test_an_exact_search_reads_only_the_result_columns(db):
    query, _ = db._construct_search_query({"sku": "sku3"}, "sku_table", ["sku"], ["id", "sku"])

    assert query == "SELECT id, sku FROM sku_table WHERE (sku) = (?);"


def test_a_result_column_that_is_not_a_plain_name_is_refused(db):
    with pytest.raises(ValueError, match="Invalid database column name"):
        db._select_list(["sku; DROP TABLE sku_table"])


# ---- start-up check ------------------------------------------------------------

def _setup(tmp_path, result_columns):
    path = tmp_path / "skus.db"
    with sqlite3.connect(path) as connection:
        connection.execute("CREATE TABLE sku_table (id TEXT, depth REAL, perimeter REAL, radius REAL, "
                           "depth_data BLOB, colour_data BLOB, sku TEXT)")
    table = {"database_table": "sku_table", "columns": COLUMNS, "searchable_columns": SEARCHED}
    if result_columns is not None:
        table["result_columns"] = result_columns
    config = {"service": {"database": {"database_name": "skus", "file_location": str(path),
                                       "search_tolerances": TOLERANCES, "max_results": 8, "tables": [table]}}}
    return DatabaseStateMachine._DatabaseStateMachine__setup_database(config)


def test_start_up_keeps_the_result_columns_for_searches(tmp_path):
    db, _, _ = _setup(tmp_path, ["id", "colour_data", "sku"])

    assert db["result_columns"] == ["id", "colour_data", "sku"]


def test_start_up_without_result_columns_returns_every_column(tmp_path):
    db, _, _ = _setup(tmp_path, None)

    assert db["result_columns"] is None


def test_start_up_refuses_a_result_column_the_table_lacks(tmp_path):
    with pytest.raises(ValueError, match=r"result_columns \['colour'\] are not columns of sku_table"):
        _setup(tmp_path, ["id", "colour"])


def test_start_up_refuses_an_empty_result_columns_list(tmp_path):
    with pytest.raises(ValueError, match="result_columns must be a non-empty list"):
        _setup(tmp_path, [])


def test_start_up_matches_result_columns_to_the_table_ignoring_case(tmp_path):
    path = tmp_path / "skus.db"
    with sqlite3.connect(path) as connection:
        connection.execute("CREATE TABLE sku_table (Id TEXT, depth REAL, perimeter REAL, radius REAL, sku TEXT)")
    table = {"database_table": "sku_table", "columns": ["id", "sku"], "searchable_columns": SEARCHED,
             "result_columns": ["id", "sku"]}
    config = {"service": {"database": {"database_name": "skus", "file_location": str(path),
                                       "search_tolerances": TOLERANCES, "tables": [table]}}}

    db, _, _ = DatabaseStateMachine._DatabaseStateMachine__setup_database(config)

    assert db["result_columns"] == ["id", "sku"]
