# Database Service

Python MQTT service for adding, updating, removing and searching SKU records
in a local SQLite database. Searches match exact values, or values within a
configured tolerance, nearest first.

## Requirements

- Python 3.8 or newer
- An MQTT broker, normally available at `localhost:1883`

## Setup

From the repository root, create a virtual environment and install the pinned
dependencies:

```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -r requirements.txt
```

`config.example.yaml` documents every setting, in the same layout as the other
services (`project`, `service_id`, `mqtt` with its `topics`, `service`,
`logging`). Under service-orchestrator the real config is written for you to
`app/configs/config.yaml` and passed with `--config`. To run by hand, copy the
example to `config.yaml` at the repository root, set the broker, database path
and table, and run:

```powershell
python app/main.py                      # reads ./config.yaml
python app/main.py --config path\to\config.yaml
```

The configured table must already exist when the service starts.

## Search settings (`service.database`)

| Setting | Effect |
|---|---|
| neither tolerance setting, or `search_threshold: 0` | exact match on every searchable column |
| `search_threshold: n` | each column may differ by `n` percent of the measured value |
| `search_tolerances: {column: {absolute: n} \| {percent: n} \| {exact: true}}` | a tolerance per column, which wins over `search_threshold`; `absolute` is in the column's own units. `exact: true` makes the column match only an equal value (for text, such as the method a depth was measured with); exact columns do not affect the nearest-first order. Every searchable column needs an entry; a bad entry stops the service at start-up. |
| `max_results: n` | with a tolerance, return only the nearest `n` rows, and read the stored images of those rows only. A search that fills the list logs a warning: more rows may fit, and the right one may have been left out |
| `full_list_warning: false` | (optional, default `true`) do not log that warning, where full lists are normal |
| `profile_match: {...}` | off when absent. After the search, leave out references whose radial depth profile differs from the live one; see below |

The search result on the output topic is `{"matches_found": n, "message_id": ...}`. When nothing comes back it
also says why, so the screen can tell the operator:

| `empty_reason` | Meaning | Extra key |
|---|---|---|
| `"size"` | no reference is inside the tolerances | - |
| `"profile"` | references were inside the tolerances, and `profile_match` removed every one | `profile_removed`: how many |
| `"outline_at_edge"` | not searched: the plate's outline was cut off at the depth region's edge (`refuse_cut_outline`) | `edge_sides`: which sides |

`empty_reason` is absent when `matches_found` is above 0.

### Cut-off outline (`refuse_cut_outline`)

depth-analysis-service can flag a plate whose outline reaches the edge of its
region (`image_options.edge_check`: `outline_at_edge`, `edge_sides`). Such a
plate's perimeter and radius read short, so it is searched as a smaller plate;
in the Churchill 800-item run (7-8 Dec 2026) this was the first cause of 146 of
236 misses (story CH-DEP-01). `refuse_cut_outline: true` (default `false`) skips
the search for a flagged plate and publishes
`{"matches_found": 0, "message_id": ..., "empty_reason": "outline_at_edge", "edge_sides": [...]}`,
so the screen can ask for the plate to be re-centred. Left `false`, a flagged
plate is searched as before and a warning is logged. A message without the flag
is searched as before either way. The flag is never stored with a reference.

With a tolerance, results always come back nearest first: each column's
distance as a share of its tolerance, summed. The service also creates an
index on the searchable columns at start-up (`idx_<table>_search`), so a search
does not read every row's stored images.

### Radial profile match (`profile_match`)

Two parts of near-equal height and outline can differ in the shape of their
well and rim, which the searchable columns cannot show. depth-analysis-service
can publish the part's median height in 2 mm rings round its centre
(`image_options.depth_profile`, JSON text in the `depth_profile` key). With
`profile_match` set, the table needs a TEXT column for it, listed in `columns`
so that Add New Part stores it. Each search then:

1. reads every row within tolerance (not only the nearest `max_results`), with
   the profile and radius columns even when `result_columns` leaves them out;
2. compares each row's stored profile with the live one: the RMS height
   difference over the rings both have, out to `edge_mm` inside the smaller
   radius, after removing the median difference (`remove_offset`), so only
   the shape counts;
3. leaves out the rows further than `max_rms_mm`, keeps the nearest
   `max_results` of the rest, and drops the columns that were read only for
   the comparison.

A row with no stored profile, a search message with no live profile, or fewer
than `min_rings` rings in common is not filtered, so references stored before
profiles were turned on are still offered.

```yaml
profile_match:
  column: depth_profile      # stored column, and the key of the live profile in the search message
  radius_column: radius
  max_rms_mm: 0.6            # Churchill: a moved part repeats to 0.12-0.25 mm; WH VPOB / APR AB6 differ by 1.15
  edge_mm: 6.0
  ring_mm: 2.0               # must equal depth-analysis-service's depth_profile.ring_mm
  min_rings: 5
  remove_offset: true
```

`profile_match: true` takes those defaults. A bad setting, or a column the
table lacks, stops the service at start-up.

**Mode `select` (opt-in, story CH-SRCH-03a).** `mode: filter` (the default)
is the behaviour above. With `mode: select` the profile chooses the list
instead of rejecting from it: every row within tolerance is compared, only a
gross mismatch over `max_rms_mm_select` (default 3.0 mm) is removed, and the
`max_results` rows nearest the live profile are kept, nearest first. Each kept
row carries `profile_rms` (mm, 3 decimals), published with the row for
object-matching's `combine_profile`. Rows that cannot be compared carry no
`profile_rms` and come after those that can, in the search's order.
`max_rms_mm` is not used in this mode.

Why: some parts' profiles change by 1-2 mm between placements (Churchill, 9 Dec
2026: WH EVB9, WHVM EVB9, SBBS WP211), so the 0.6 mm filter removes the right
part on about 1 press in 5. Tested offline on the trial data with
object-matching ranking on colour and profile together, the right part was
first on 65 of 100 presses of trial A (filter: 47) and 504 of 579 of the
800-item run (filter: 477); the lookalikes stay out because the nearest
profiles fill the list.

```yaml
profile_match:
  mode: select
  max_rms_mm_select: 3.0
```

If an instruction carries a `message_id`, the service waits for the
measurements and images with the same `message_id` and discards older ones, so
a cycle never uses data captured for an earlier instruction. Without one it
uses the next message on each topic, as before.

### Reference capture from several scans (`reference_scans`, opt-in)

Absent or `false` (default): Add New Part (`write_database` or `update_sku`) stores the one scan it was pressed
with, as before. With `reference_scans: true` (or the mapping below) each press is one scan, and the part is
stored only when `count` scans agree (story CH-REF-01a):

- a scan whose outline depth-analysis flagged as cut off at the region's edge (`outline_at_edge`, from its
  `image_options.edge_check`), or with no depth measurement, is refused and does not count;
- when `count` scans are in, their heights must lie within `max_depth_mm` and their perimeters within
  `max_perimeter_pct` of the mean perimeter (both inclusive). If not, nothing is stored and the count starts again:
  a mixed set is never averaged;
- an agreeing set is stored with the mean depth, perimeter and radius; every other column (images, depth profile,
  depth method) comes from the scan nearest the mean, and the SKU and description from the last press;
- a SKU already stored is replaced, after its old row is copied to `<table>_replaced` with a `replaced_at` time.
  If that copy fails, the part is not replaced;
- a press for another SKU, scans older than `timeout_s`, or the instruction `cancel_reference_scans` discard the
  scans so far.

```yaml
reference_scans:
  count: 3
  max_depth_mm: 0.5          # Churchill 9 Dec 2026: presses of one part scatter 0.35 mm (pooled); confirm on site
  max_perimeter_pct: 1.0
  timeout_s: 600
```

Each press is answered on the topic named `reference_status`, when the config lists one (publish only):
`{"message_id", "sku", "status", "scan", "of", "text"}`, with `status` one of `scan_accepted`, `scan_at_edge`,
`no_measurement`, `scans_disagree`, `stored`, `store_failed`, and `text` for the operator.

Why: on 9 Dec 2026, 10 of 80 single-scan references at Churchill had been captured with the plate past the edge
of the depth region (perimeters 23-88 mm short); three-scan means cut trial A's median height error from 0.23 to
0.14 mm; and three scans of parts with a low rim disagreed by 55 mm in perimeter, so a mixed set must be refused.

Known debt: collating measurements is not the database's role by its definition. It belongs in a translation
service between the measuring services and the database; it is kept in `dependencies/reference_scans.py` so it
can be moved there.

### Correcting a stored part (`edit_row`, opt-in per table)

An admin can correct the editable columns of one stored part, for example rename a part saved as "TBD", without
measuring it again (story DB-31; the message was agreed in ui-service-new UI-46). Nothing can be edited unless the
table lists the columns that may be:

```yaml
tables:
  - database_table: test_table
    editable_columns: ["sku"]     # absent (the default): edit_row is refused for this table
```

`id` can never be editable; a wrong list stops the service at start-up. The request, on the instruction topic:
`{"database_instruction": "edit_row", "database_name", "database_table", "id": <row id>, "fields": {"sku": "NEW"},
"message_id"}`. It changes only the named columns of the row with that `id`, and only when every one is editable,
non-empty text, the row exists and, for `sku`, no other row has the new name. Unlike `update_sku`, which re-captures
the part with that SKU, it never writes a new row.

Every request is answered on the topic named `edit_status` when the config lists one (publish only), otherwise on
`<project>/database/<service_id>/edit_status`: `{"message_id", "ok": true|false, "text"}`, with `text` saying what
was saved or why nothing was (the table allows no edits, a column that cannot be edited, the name is taken, no such
row). Each answer is logged, at INFO when saved and at WARNING when refused.

Names are compared exactly, as `update_sku` does: `abc` and `ABC` are different parts. A rename between the presses of a `reference_scans` set does not reach the scans already taken: finish or cancel the set first.

## Images from camera-service-new

By default an image topic reads the old camera-service's JSON packet (with
`<topic>/bytes` when it publishes bytes). Add `camera_format: new` to an image
topic (`depth_data`, `colour_data`) to read camera-service-new instead:

```yaml
    - name: colour_data
      topic: project/camera/colour_1/image
      is_subscribe: true
      is_trigger: false
      wait_in_search: false
      camera_format: new
```

The topic then carries either a JSON image notice naming a shared-memory slot
(`publish.image_transport: shared_memory`) or a binary frame, possibly a chunk
trail on `<topic>/<n>` (`mqtt`); the service handles both. It copies the image
the moment it arrives, because it never acknowledges the camera's slots (the
analysis services do) and an unacknowledged slot is reclaimed after the
camera's `shared_memory_reclaim_ms`. A notice it cannot read (pool gone, image
overwritten) is logged as a warning and treated as an image that never came, so
the usual wait times out.

The raw pixels are encoded on a separate thread, so neither a search nor the
next instruction waits for it, and stored in the same BLOB format as before: 8-bit
pixels (`bgr8`, `mono8`) as JPEG at OpenCV's default quality, 16-bit pixels
(`mono16`) as a lossless 16-bit PNG, each in a single strip. The 16-bit depth
values are the LJ-S counts (0 = no reading), not millimetres. Pairing with the
instruction is by `message_id`, which the new camera copies from its trigger.

To record what the stored values mean, add a `<topic name>_units` column (for
example `depth_data_units TEXT`) to the table and to `columns`. When the camera
sends its height scale with the image (`depth_counts`), that scale is stored there
as JSON text, `{"zero": 32768, "mm_per_count": 0.0102}`: mm = (count - zero) *
mm_per_count. Images without a scale leave it empty. Without the column nothing
changes.

## MySQL

Only SQLite works. `MysqlDatabaseActions` exists but cannot be used yet: it is
missing four required methods (so it cannot be created), calls a
`_disconnect` method that does not exist, has no search queries, and nothing
in the config selects it. It will be fixed during the database-service rework.

Run the test suite with:

```powershell
python -m pytest test
```

## MQTT API

Subscribe to `[project_name]/db/search/sku_data` for commands and publish results to
`[project_name]/db/search/matching_sku`.

Search command:

```json
{
	"command": "search_phrase",
	"database_name": "[project_name]_database",
	"destination": "sku_table",
	"diameter": 100.0,
	"area": 250.0
}
```

`command`, `database_name`, and `destination` identify the request. Any other
non-null fields are used as search columns, within the tolerances described
under *Search settings*. The response is JSON keyed by row index, nearest
first, with each row mapped to its column names.

Add command:

```json
{
	"command": "add_phrase",
	"database_name": "[project_name]_database",
	"destination": "sku_table",
	"diameter": 100.0,
	"area": 250.0,
    "perimeter": 500
}
```

## Project layout

- `app/` - service entrypoint and database/MQTT dependencies
- `config.example.yaml` - the documented config layout
- `docs/` - supporting documentation and license
- `test/` - pytest tests
- `tools/` - operational helper documentation

