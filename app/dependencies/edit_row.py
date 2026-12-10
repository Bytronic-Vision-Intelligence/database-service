'''edit_row: an admin corrects a stored part's editable columns (story DB-31).

Request on the instruction topic, agreed in ui-service-new UI-46:
    {"database_instruction": "edit_row", "database_name", "database_table", "id": <row id>,
     "fields": {"sku": "NEW"}, "message_id"}
Reply on <project>/database/<service_id>/edit_status (or the configured edit_status topic):
    {"message_id", "ok": true|false, "text"}

Opt-in per table with editable_columns (e.g. ["sku"]): without it nothing can be edited. Unlike update_sku,
which re-captures the part with that SKU, edit_row changes only the named columns of one existing row, and
never falls back to a write.
'''
import logging

logger = logging.getLogger(__name__)

#: Columns no request may change, whatever the config says: the row's identity.
NEVER_EDITABLE = ("id",)


def parse_editable_columns(tables: list) -> dict:
    '''{table name: [column, ...]} from each table's optional editable_columns; refused at start-up when wrong.'''
    editable = {}
    for table in tables or []:
        columns = table.get("editable_columns")
        if columns is None:
            continue
        name = table.get("database_table")
        if not isinstance(columns, list) or not all(isinstance(column, str) and column for column in columns):
            raise ValueError(f"Error : editable_columns of {name} must be a list of column names")
        refused = [column for column in columns if column.lower() in NEVER_EDITABLE]
        if refused:
            raise ValueError(f"Error : editable_columns of {name} cannot include {refused}")
        editable[name] = list(columns)
    return editable


def edit_row(database, table: str, row_id, fields, editable: dict) -> tuple[bool, str]:
    '''Changes the named columns of one row, when every one is editable; (ok, text for the operator).'''
    allowed = editable.get(table) or []
    if not allowed:
        return False, f"{table} allows no edits"
    if not isinstance(fields, dict) or not fields:
        return False, "Nothing to change"
    if row_id is None or row_id == "":
        return False, "No row id given"
    refused = [column for column in fields if column not in allowed]
    if refused:
        return False, f"{', '.join(map(str, refused))} cannot be edited in {table}"
    for column, value in fields.items():
        if not isinstance(value, str) or not value.strip():
            return False, f"{column} needs a new value"
    fields = {column: value.strip() for column, value in fields.items()}
    if not database.row_exists(table, row_id):
        return False, f"No row {row_id} in {table}"
    for column, value in fields.items():
        # SQLite column names ignore case, so "Sku" is the sku column too
        if column.lower() == "sku" and database.value_taken(table, column, value, row_id):
            return False, f"{value} is already taken by another part"
    database.edit_row(table, row_id, fields)
    changed = ", ".join(f"{column} = {value}" for column, value in fields.items())
    return True, f"Saved: {changed}"
