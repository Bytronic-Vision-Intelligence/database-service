from logging import info

from .base_functions.state import State


class InsertState(State):
    """Append one inspection row. Missing values are stored blank."""

    def __init__(self, state_machine, message, state_id="Insert State"):
        super().__init__(state_machine, state_id)
        self.message = message

    def tick(self):
        from .idle_state import IdleState
        try:
            message = self.message if isinstance(self.message, dict) else {}
            database_name = message.get("database_name")
            table = message.get("database_table")
            spec = (getattr(self.my_state_machine, "tables", None) or {}).get(table) or {}
            columns = list(spec.get("columns") or message.get("columns") or [])
            database = self.my_state_machine.database[database_name]
            database.insert_row(table, message, columns)
            info(f"Inserted a row into {database_name}.{table}")
        except Exception as exc:
            info(f"Error inserting result row: {exc}")
            print(f"Error inserting result row: {exc}")

        self.my_state_machine.change_state(IdleState(self.my_state_machine))
