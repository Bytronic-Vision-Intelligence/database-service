import pytest

from app.dependencies.database_actions.sqlite_database_actions import SqliteDatabaseActions


@pytest.fixture
def db():
    '''An in-memory database with a single sku_table, mirroring the shape
    described in config.yaml.'''
    actions = SqliteDatabaseActions(":memory:")
    actions.connection.execute(
        "CREATE TABLE sku_table (id INTEGER PRIMARY KEY, diameter REAL, area REAL)"
    )
    return actions


def test_insert_row_stores_missing_values_as_null(db):
    columns = [
        "NAVBatchCode", "ProductCode", "datetime", "colour_camera_result",
        "failure_reason", "bom_expected", "bom_detected", "bom_missing", "bom_extra",
    ]
    quoted = ", ".join(f'"{column}"' for column in columns)
    db.connection.execute(f"CREATE TABLE results_bom ({quoted})")
    db.insert_row("results_bom", {
        "NAVBatchCode": "NB1",
        "ProductCode": "  ",
        "datetime": "2026-11-16 10:00:00",
        "colour_camera_result": "fail",
        "bom_expected": ["meat", "cheese"],
        "bom_detected": ["meat"],
        "bom_missing": ["cheese"],
    }, columns)

    row = db.connection.execute("SELECT * FROM results_bom").fetchone()
    assert row == (
        "NB1", None, "2026-11-16 10:00:00", "fail", None,
        '["meat", "cheese"]', '["meat"]', '["cheese"]', None,
    )


def test_check_table_exists_distinguishes_present_from_missing(db):
    # main() refuses to start when this returns False, so both branches matter
    assert db.check_table_exists("sku_table") is True
    assert db.check_table_exists("no_such_table") is False


def test_set_database_map_reads_column_names_in_order(db):
    # _map_from_database zips against this, so order is part of the contract
    db.set_database_map("sku_table")
    assert db.database_map == ["id", "diameter", "area"]


def test_construct_search_query_returns_every_row_when_nothing_is_searchable(db):
    query, parameters = db._construct_search_query({}, "sku_table", [])

    assert query == "SELECT * FROM sku_table"
    assert parameters == ()


def test_construct_search_query_drops_control_keys_and_nulls(db):
    terms = {
        "command": "search_phrase",
        "database_name": "churchill_database",
        "destination": "sku_table",
        "depth": 100.0,
    }
    headers = ["depth"]
    query, parameters = db._construct_search_query(terms, "sku_table", headers)

    assert query == "SELECT * FROM sku_table WHERE (depth) = (?);"
    assert parameters == (100.0,)


def test_construct_fuzzy_search_query_pairs_each_value_with_the_threshold(db):
    terms = {
        "command": "search_phrase",
        "database_name": "churchill_database",
        "destination": "sku_table",
        "depth": 100.0,
        "radius": 250
    }
    headers = ["depth", "radius"]
    query, parameters = db._construct_fuzzy_search_query(terms, "sku_table", 20,headers)

    assert "ABS(depth - ?) <= ? AND ABS(radius - ?) <= ?" in query
    assert parameters == (100.0, 20, 250.0, 50)


def test_map_from_database_keys_rows_by_index_then_column(db):
    rows = [(1, 100.0, 250.0), (2, 105.0, 260.0)]
    mapped = db._map_from_database(rows, ["id", "diameter", "area"])

    assert mapped == {
        0: {"id": 1, "diameter": 100.0, "area": 250.0},
        1: {"id": 2, "diameter": 105.0, "area": 260.0},
    }
