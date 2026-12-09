"""profile_match: after the search, leave out references whose radial depth profile differs from the live one.

Added after the Churchill trial of 2026-12-02, where WH VPOB and APR AB6 (1.7 mm apart in height, near-equal
outlines) reached colour matching together; their profiles differ by about 1.15 mm RMS, repeat scans by 0.12-0.25 mm."""

import json
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "app"))   # state modules import "dependencies."

from dependencies.database_actions.profile_match import (  # noqa: E402
    filter_by_profile, parse_profile_match, profile_distance, read_profile, select_by_profile)
from dependencies.database_actions.sqlite_database_actions import SqliteDatabaseActions  # noqa: E402
from dependencies.state_machine.search_state import SearchState  # noqa: E402

TOLERANCES = {"depth": {"absolute": 2}, "perimeter": {"percent": 2.5}, "radius": {"percent": 2.5}}
SEARCHED = ["depth", "perimeter", "radius"]
COLUMNS = ["id", "depth", "perimeter", "radius", "depth_profile", "colour_data", "sku"]
SETTINGS = parse_profile_match({}, COLUMNS)
WELL = [20.0 + 0.05 * ring ** 1.5 for ring in range(40)]          # a shallow well rising to its rim, 2 mm rings
DEEPER = [h - 1.5 + 0.004 * ring ** 2 for ring, h in enumerate(WELL)]   # another shape, 1.5 mm offset removed


def as_text(profile):
    return json.dumps(profile)


def test_off_unless_configured():
    assert parse_profile_match(None, COLUMNS) is None
    assert parse_profile_match(False, COLUMNS) is None


def test_true_takes_the_defaults():
    assert parse_profile_match(True, COLUMNS)["max_rms_mm"] == 0.6


@pytest.mark.parametrize("bad", [
    "on", {"limit": 1}, {"column": "nope"}, {"radius_column": "nope"}, {"max_rms_mm": 0}, {"ring_mm": -2},
    {"edge_mm": -1}, {"min_rings": 0}, {"min_rings": 2.5}, {"remove_offset": "yes"}, {"max_rms_mm": True}])
def test_bad_settings_are_refused_at_start_up(bad):
    with pytest.raises(ValueError):
        parse_profile_match(bad, COLUMNS)


def test_column_names_ignore_case_like_sqlite():
    assert parse_profile_match({"column": "DEPTH_PROFILE"}, COLUMNS) is not None


@pytest.mark.parametrize("value", [None, "", "not json", "{}", b"[1, 2]"])
def test_unreadable_profiles_are_none_except_bytes_of_a_list(value):
    assert read_profile(value) == ([1, 2] if value == b"[1, 2]" else None)


def test_a_uniform_offset_is_not_a_shape_difference():
    shifted = [h + 0.9 for h in WELL]
    assert profile_distance(shifted, WELL, 80, 80, SETTINGS) == pytest.approx(0, abs=1e-9)
    raw = {**SETTINGS, "remove_offset": False}
    assert profile_distance(shifted, WELL, 80, 80, raw) == pytest.approx(0.9)


def test_rings_near_the_smaller_rim_are_left_out():
    spoilt = WELL[:]
    spoilt[30:] = [h + 9 for h in WELL[30:]]                      # beyond 60 mm, a rim the other part lacks
    assert profile_distance(spoilt, WELL, 66, 90, SETTINGS) == pytest.approx(0, abs=1e-9)


def test_rings_without_a_reading_are_skipped():
    holes = [None if ring % 3 == 0 else h for ring, h in enumerate(WELL)]
    assert profile_distance(holes, WELL, 80, 80, SETTINGS) == pytest.approx(0, abs=1e-9)


def test_too_few_rings_cannot_be_compared():
    assert profile_distance(WELL[:4], DEEPER[:4], 80, 80, SETTINGS) is None
    assert profile_distance(WELL, DEEPER, 15, 15, SETTINGS) is None   # 9 mm usable: 4 rings


def _results(*profiles):
    return {n: {"sku": f"sku{n}", "radius": 80.0, "depth_profile": p} for n, p in enumerate(profiles)}


def test_a_different_shape_is_left_out_and_the_rest_renumbered():
    live = {"depth_profile": as_text(WELL), "radius": 80.0}
    kept = filter_by_profile(_results(as_text(DEEPER), as_text(WELL), as_text(WELL)), live, SETTINGS)
    assert [r["sku"] for r in kept.values()] == ["sku1", "sku2"]
    assert list(kept) == [0, 1]


def test_references_without_a_profile_are_kept():
    live = {"depth_profile": as_text(WELL), "radius": 80.0}
    kept = filter_by_profile(_results(None, "", as_text(DEEPER)), live, SETTINGS)
    assert [r["sku"] for r in kept.values()] == ["sku0", "sku1"]


def test_without_a_live_profile_nothing_is_filtered(caplog):
    kept = filter_by_profile(_results(as_text(DEEPER), as_text(WELL)), {"radius": 80.0}, SETTINGS)
    assert len(kept) == 2
    assert "no depth_profile" in caplog.text


def test_the_nearest_max_results_that_pass_are_kept():
    live = {"depth_profile": as_text(WELL), "radius": 80.0}
    results = _results(as_text(DEEPER), as_text(WELL), as_text(DEEPER), as_text(WELL), as_text(WELL))
    kept = filter_by_profile(results, live, SETTINGS, max_results=2)
    assert [r["sku"] for r in kept.values()] == ["sku1", "sku3"]


def test_columns_read_only_for_the_comparison_are_dropped():
    live = {"depth_profile": as_text(WELL), "radius": 80.0}
    kept = filter_by_profile(_results(as_text(WELL)), live, SETTINGS, drop_columns=("depth_profile",))
    assert "depth_profile" not in kept[0] and kept[0]["radius"] == 80.0


# --- through the search, on a real SQLite table ------------------------------------------------------

@pytest.fixture
def database():
    actions = SqliteDatabaseActions(":memory:")
    actions.connection.execute(
        "CREATE TABLE sku_table (id TEXT, depth REAL, perimeter REAL, radius REAL, depth_profile TEXT, "
        "colour_data BLOB, sku TEXT)")
    rows = [("a", 50.8, 500.0, 80.0, as_text(DEEPER), b"c", "APR AB6"),       # nearest, wrong shape
            ("b", 49.2, 500.0, 80.0, as_text(WELL), b"c", "WH VPOB"),
            ("c", 49.0, 500.0, 80.0, None, b"c", "OLD REF"),                  # stored before profiles
            ("d", 49.5, 500.0, 80.0, as_text(WELL), b"c", "WH VPOB 2")]
    actions.connection.executemany("INSERT INTO sku_table VALUES (?, ?, ?, ?, ?, ?, ?)", rows)
    actions.set_database_map("sku_table")
    return actions


class _Machine:
    def __init__(self):
        self.service_output = SimpleNamespace(topic="db/out")
        self.published = []
        self.mqtt_client = SimpleNamespace(publish=lambda topic, payload: self.published.append(json.loads(payload)))


def _search(database, profile_match, result_columns, max_results, live=None, **extra):
    db = {"test_db": database, "max_results": max_results, "result_columns": result_columns, **extra,
          "profile_match": parse_profile_match(profile_match, COLUMNS) if profile_match is not None else None}
    if db["profile_match"] is not None and result_columns is not None:
        extra = [c for c in ("depth_profile", "radius") if c not in result_columns]
        db["profile_columns"], db["profile_drop"] = result_columns + extra, tuple(extra)
    message = {"database_name": "test_db", "database_table": "sku_table", "message_id": "m1",
               "depth": 50.4, "perimeter": 500.0, "radius": 80.0, "depth_profile": as_text(WELL), **(live or {})}
    machine = _Machine()
    state = SearchState.__new__(SearchState)
    state.my_state_machine = machine
    return state._fuzzy_search_database(machine.mqtt_client, message, db, SEARCHED, TOLERANCES), machine


def test_search_without_profile_match_is_unchanged(database):
    results, _ = _search(database, None, ["sku"], 2)
    assert [r["sku"] for r in results.values()] == ["APR AB6", "WH VPOB 2"]


def test_search_with_profile_match_drops_the_wrong_shape_and_still_fills_the_list(database):
    results, machine = _search(database, {}, ["sku"], 2)
    assert [r["sku"] for r in results.values()] == ["WH VPOB 2", "WH VPOB"]
    assert all(list(r) == ["sku"] for r in results.values())      # profile and radius read, then dropped
    assert machine.published[0]["matches_found"] == 2


def test_search_with_profile_match_keeps_references_without_a_profile(database):
    results, _ = _search(database, {}, None, None)
    assert [r["sku"] for r in results.values()] == ["WH VPOB 2", "WH VPOB", "OLD REF"]


# --- why a search came back empty (story CH-SRCH-01) --------------------------------------------------

def test_an_empty_list_after_the_profile_step_says_profile(database):
    # only the wrong-shape reference is left in the window: the size matched, the profile removed it
    database.connection.execute("DELETE FROM sku_table WHERE id != 'a'")
    results, machine = _search(database, {}, ["sku"], 8)
    assert results is None
    assert machine.published == [{"matches_found": 0, "message_id": "m1", "empty_reason": "profile",
                                  "profile_removed": 1}]


def test_an_empty_list_from_the_tolerances_says_size(database):
    results, machine = _search(database, {}, ["sku"], 8, live={"depth": 80.0})
    assert results is None
    assert machine.published == [{"matches_found": 0, "message_id": "m1", "empty_reason": "size"}]


def test_an_empty_list_without_profile_match_says_size(database):
    _, machine = _search(database, None, ["sku"], 8, live={"depth": 80.0})
    assert machine.published[0]["empty_reason"] == "size" and "profile_removed" not in machine.published[0]


def test_a_list_with_results_has_no_empty_reason(database):
    _, machine = _search(database, {}, ["sku"], 2)
    assert machine.published == [{"matches_found": 2, "message_id": "m1"}]


# --- start-up ------------------------------------------------------------------------------------------

def _setup(tmp_path, profile_match, result_columns, **database_extra):
    path = tmp_path / "refs.db"
    import sqlite3
    with sqlite3.connect(path) as connection:
        connection.execute("CREATE TABLE sku_table (id TEXT, depth REAL, perimeter REAL, radius REAL, "
                           "depth_profile TEXT, colour_data BLOB, sku TEXT)")
    from dependencies.state_machine.database_state_machine import DatabaseStateMachine
    table = {"database_table": "sku_table", "columns": COLUMNS, "searchable_columns": SEARCHED}
    if result_columns is not None:
        table["result_columns"] = result_columns
    database = {"database_name": "refs", "file_location": str(path), "search_tolerances": TOLERANCES,
                "max_results": 8, "tables": [table], **database_extra}
    if profile_match is not None:
        database["profile_match"] = profile_match
    db, _, _ = DatabaseStateMachine._DatabaseStateMachine__setup_database({"service": {"database": database}})
    return db


def test_start_up_without_profile_match_reads_as_before(tmp_path):
    db = _setup(tmp_path, None, ["id", "sku"])
    assert db["profile_match"] is None and db["profile_columns"] is None


def test_start_up_adds_the_columns_the_comparison_needs(tmp_path):
    db = _setup(tmp_path, {"max_rms_mm": 0.6}, ["id", "radius", "sku"])
    assert db["profile_columns"] == ["id", "radius", "sku", "depth_profile"]
    assert db["profile_drop"] == ("depth_profile",)


def test_start_up_refuses_a_profile_column_the_table_lacks(tmp_path):
    with pytest.raises(ValueError):
        _setup(tmp_path, {"column": "shape"}, None)


# --- a full list is warned about ---------------------------------------------------------------------

def test_a_search_that_fills_max_results_is_warned_about(database, caplog):
    _search(database, None, ["sku"], 2)
    assert "filled max_results (2)" in caplog.text


def test_a_search_below_max_results_is_not_warned_about(database, caplog):
    _search(database, {}, ["sku"], 8)          # the profile leaves 3 of 4, under 8
    assert "filled max_results" not in caplog.text


def test_no_warning_without_a_limit(database, caplog):
    _search(database, None, None, None)
    assert "filled max_results" not in caplog.text


def test_a_full_list_is_not_warned_about_when_the_warning_is_off(database, caplog):
    results, machine = _search(database, None, ["sku"], 2, full_list_warning=False)
    assert "filled max_results" not in caplog.text
    assert len(results) == 2 and machine.published[0]["matches_found"] == 2      # the search itself is unchanged


def test_start_up_warns_about_full_lists_by_default(tmp_path):
    assert _setup(tmp_path, None, None)["full_list_warning"] is True


def test_start_up_reads_full_list_warning_off(tmp_path):
    assert _setup(tmp_path, None, None, full_list_warning=False)["full_list_warning"] is False


def test_start_up_refuses_a_full_list_warning_that_is_not_true_or_false(tmp_path):
    with pytest.raises(ValueError):
        _setup(tmp_path, None, None, full_list_warning="no")


# --- refuse_cut_outline (story CH-DEP-01) ---------------------------------------------------------------

CUT = {"outline_at_edge": True, "edge_sides": ["right"]}


def test_a_cut_outline_is_not_searched_when_refused(database):
    results, machine = _search(database, {}, ["sku"], 2, live=CUT, refuse_cut_outline=True)
    assert results is None
    assert machine.published == [{"matches_found": 0, "message_id": "m1", "empty_reason": "outline_at_edge",
                                  "edge_sides": ["right"]}]


def test_a_cut_outline_is_searched_when_not_refused(database):
    results, machine = _search(database, {}, ["sku"], 2, live=CUT)
    assert [r["sku"] for r in results.values()] == ["WH VPOB 2", "WH VPOB"]
    assert machine.published == [{"matches_found": 2, "message_id": "m1"}]


def test_a_whole_outline_is_searched_when_refusing(database):
    results, _ = _search(database, {}, ["sku"], 2, live={"outline_at_edge": False, "edge_sides": []},
                         refuse_cut_outline=True)
    assert [r["sku"] for r in results.values()] == ["WH VPOB 2", "WH VPOB"]


def test_refusing_without_an_edge_check_searches_as_before(database):
    results, _ = _search(database, {}, ["sku"], 2, refuse_cut_outline=True)
    assert [r["sku"] for r in results.values()] == ["WH VPOB 2", "WH VPOB"]


@pytest.mark.parametrize("bad", ["yes", 1, None])
def test_refuse_cut_outline_must_be_true_or_false(tmp_path, bad):
    with pytest.raises(ValueError, match="refuse_cut_outline"):
        _setup(tmp_path, None, None, refuse_cut_outline=bad)


# --- mode "select" (story CH-SRCH-03a): the profile chooses the list, it does not reject ------------------
# Tested offline on 9 Dec 2026 (`profile as score/hybrid.py`): trial A 65 of 100 right first (filter 47), the
# 800-item run setups B-E 504 of 579 (filter 477). The fixture's wrong shape, APR AB6, is 1.65 mm RMS from WELL.

def test_filter_mode_is_the_default():
    assert SETTINGS["mode"] == "filter"
    assert parse_profile_match({"mode": "select"}, COLUMNS)["max_rms_mm_select"] == 3.0


@pytest.mark.parametrize("bad", [{"mode": "rank"}, {"mode": True}, {"max_rms_mm_select": 0},
                                 {"max_rms_mm_select": "3"}])
def test_bad_select_settings_are_refused_at_start_up(bad):
    with pytest.raises(ValueError):
        parse_profile_match(bad, COLUMNS)


def test_select_mode_keeps_the_nearest_by_profile_and_removes_none(database):
    results, machine = _search(database, {"mode": "select"}, ["sku"], 8)
    assert [r["sku"] for r in results.values()] == ["WH VPOB 2", "WH VPOB", "APR AB6", "OLD REF"]
    assert list(results) == [0, 1, 2, 3]
    assert machine.published == [{"matches_found": 4, "message_id": "m1"}]


def test_select_mode_fills_max_results_with_the_nearest_profiles(database):
    results, _ = _search(database, {"mode": "select"}, ["sku"], 2)
    assert [r["sku"] for r in results.values()] == ["WH VPOB 2", "WH VPOB"]


def test_select_mode_drops_only_gross_mismatches(database):
    results, _ = _search(database, {"mode": "select", "max_rms_mm_select": 1.5}, ["sku"], 8)
    assert [r["sku"] for r in results.values()] == ["WH VPOB 2", "WH VPOB", "OLD REF"]


def test_select_mode_reports_profile_rms_per_reference(database):
    results, _ = _search(database, {"mode": "select"}, ["sku"], 8)
    rms = {r["sku"]: r.get("profile_rms") for r in results.values()}
    assert rms["WH VPOB 2"] == pytest.approx(0, abs=1e-6) and rms["APR AB6"] == pytest.approx(1.655, abs=1e-3)
    assert "profile_rms" not in [r for r in results.values() if r["sku"] == "OLD REF"][0]
    assert all(set(r) <= {"sku", "profile_rms"} for r in results.values())   # read-only columns dropped


def test_references_without_a_profile_come_last():
    live = {"depth_profile": as_text(WELL), "radius": 80.0}
    settings = {**SETTINGS, "mode": "select"}
    kept = select_by_profile(_results(None, as_text(DEEPER), as_text(WELL)), live, settings)
    assert [r["sku"] for r in kept.values()] == ["sku2", "sku1", "sku0"]


def test_select_mode_without_a_live_profile_keeps_the_search_order(caplog):
    kept = select_by_profile(_results(as_text(DEEPER), as_text(WELL)), {"radius": 80.0},
                             {**SETTINGS, "mode": "select"}, max_results=1)
    assert [r["sku"] for r in kept.values()] == ["sku0"]
    assert "no depth_profile" in caplog.text


def test_filter_mode_results_carry_no_profile_rms(database):
    results, _ = _search(database, {}, ["sku"], 8)
    assert all("profile_rms" not in r for r in results.values())


def test_profile_rms_is_published_with_each_reference():
    from dependencies.mqtt.mqtt_functions import packetise_results
    from dependencies.state_machine.publish_state import published_columns
    results = {0: {"sku": "a", "profile_rms": 0.21}, 1: {"sku": "b"}}
    packets = packetise_results(results, published_columns(["sku"], results), "t")
    assert [p["payload"] for p in packets] == [{"packet_number": 0, "sku": "a", "profile_rms": 0.21},
                                               {"packet_number": 1, "sku": "b", "profile_rms": None}]
    assert published_columns(["sku"], {0: {"sku": "a"}}) == ["sku"]
