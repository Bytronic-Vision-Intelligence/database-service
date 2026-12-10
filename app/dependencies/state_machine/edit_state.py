'''One edit_row request (story DB-31; see dependencies.edit_row): change an existing part's editable columns.

Every request is answered on the edit_status topic with {"message_id", "ok", "text"}, logged at INFO when the row
is changed and at WARNING when it is refused.
'''
from json import dumps
import logging

from .base_functions.state import State
from dependencies.edit_row import edit_row

logger = logging.getLogger(__name__)


class EditState(State):
    def __init__(self, state_machine, message, state_id="Edit State"):
        super().__init__(state_machine, state_id)
        self.message = message

    def tick(self):
        machine = self.my_state_machine
        message = self.message
        name, table = message.get("database_name"), message.get("database_table")
        database = machine.database.get(name) if isinstance(name, str) else None
        if database is None:
            ok, text = False, f"No database {name}"
        else:
            try:
                ok, text = edit_row(database, table, message.get("id"), message.get("fields"), machine.editable_columns)
            except Exception as error:   # a database error must not stop the service; the admin is told
                logger.error("edit_row on %s row %s failed: %s", table, message.get("id"), error)
                ok, text = False, "The change could not be saved: see the database log"
        if ok:
            logger.info("edit_row %s row %s: %s", table, message.get("id"), text)
        else:
            logger.warning("edit_row %s row %s refused: %s", table, message.get("id"), text)
        machine.mqtt_client.publish(
            machine.edit_status.topic, dumps({"message_id": message.get("message_id"), "ok": ok, "text": text}))
        from .idle_state import IdleState
        machine.change_state(IdleState(machine))
