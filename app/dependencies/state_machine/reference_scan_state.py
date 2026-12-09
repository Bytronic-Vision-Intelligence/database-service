'''One Add New Part press with reference_scans on (story CH-REF-01a; see dependencies.reference_scans).

Gathers the press's measurements and images as WriteState does, counts it as one scan, and stores the part only
when enough agreeing scans are in. Every press is answered on the optional reference_status topic:
{"message_id", "sku", "status", "scan", "of", "text"}, status one of scan_accepted, scan_at_edge, no_measurement,
scans_disagree, stored, store_failed, so the screen can say what to do next.
'''
from datetime import datetime
from json import dumps
import logging
from time import monotonic

from .base_functions.state import State
from dependencies.image_storage_functions import image_to_storage
from dependencies.mqtt.topic import check_for_matching_message
from dependencies.reference_scans import backup_replaced_row

logger = logging.getLogger(__name__)


class ReferenceScanState(State):
    def __init__(self, state_machine, message, state_id="Reference Scan State"):
        super().__init__(state_machine, state_id)
        self.message = message

    def tick(self):
        machine = self.my_state_machine
        scan = dict(self.message)
        for subscriber in machine.blocking_subscribers:
            subscriber_data = check_for_matching_message(subscriber, self.message.get("message_id"))
            if "image" in subscriber_data:
                subscriber_data[subscriber.name] = image_to_storage(subscriber_data.pop("image"), subscriber.name)
            scan.update(subscriber_data)

        outcome = machine.reference_scans.add(scan, monotonic())
        store = outcome.pop("store")
        if store is not None:
            outcome = {**outcome, **self._store(store)}
        self._publish(outcome)
        from .idle_state import IdleState
        machine.change_state(IdleState(machine))

    def _store(self, row: dict) -> dict:
        '''adds the part, or replaces it after keeping the old row in <table>_replaced'''
        name, table = self.message.get("database_name"), self.message.get("database_table")
        database = self.my_state_machine.database[name]
        now = datetime.now()
        row["date_added"] = now
        try:
            if database.check_exists("sku", row["sku"], table):
                backup_replaced_row(database, table, row["sku"], now.isoformat(sep=" ", timespec="seconds"))
                database.update_sku(table, row, self.my_state_machine.headers)
                logger.info("Reference scans: %s replaced; the old row is in %s_replaced", row["sku"], table)
            else:
                database.add_sku(table, row, self.my_state_machine.headers)
                logger.info("Reference scans: %s added", row["sku"])
        except Exception as error:   # a failed backup must not let the replace go ahead
            logger.error("Reference scans: %s not stored: %s", row.get("sku"), error)
            return {"status": "store_failed", "text": f"{row.get('sku')} could not be stored: see the database log"}
        return {"status": "stored"}

    def _publish(self, outcome: dict):
        topic = getattr(self.my_state_machine, "reference_status", None)
        if topic is None:
            return
        payload = {"message_id": self.message.get("message_id"), **outcome}
        self.my_state_machine.mqtt_client.publish(topic.topic, dumps(payload))
