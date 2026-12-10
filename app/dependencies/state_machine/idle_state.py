from .base_functions.state import State
from .search_state import SearchState
from .write_state import WriteState
from .remove_state import RemoveState
from .update_state import UpdateState
from .reference_scan_state import ReferenceScanState
from .edit_state import EditState
from dependencies.mqtt.mqtt_functions import *
from dependencies.mqtt.topic import check_for_messages
import logging

logger = logging.getLogger(__name__)

class IdleState(State):
    '''A state to control the idle process'''
    def __init__(self, state_machine, state_id = "Idle State"):
        super().__init__(state_machine, state_id)

    def tick(self):
        '''Waits for a message to be received from the UI, then switches to the appropriate
        state based on the given command found under the database_instruction key'''
        self.__mqtt_watchdog()
        message = check_for_messages(self.my_state_machine.ui_request)
        instruction = message.get("database_instruction")
        if instruction == None: return
        self.my_state_machine.message_id = message.get("message_id")

        if instruction == "search_database":
            self.my_state_machine.change_state(SearchState(
                self.my_state_machine, message
            ))
        if instruction in ("write_database", "update_sku") and getattr(self.my_state_machine, "reference_scans", None):
            # CH-REF-01a: each Add New Part press is one scan of several
            self.my_state_machine.change_state(ReferenceScanState(self.my_state_machine, message))
            return
        if instruction == "cancel_reference_scans":
            if getattr(self.my_state_machine, "reference_scans", None):
                self.my_state_machine.reference_scans.cancel()
                logger.info("Reference scans cancelled; nothing stored")
            return
        if instruction == "write_database":
            self.my_state_machine.change_state(WriteState(
                self.my_state_machine, message
            ))
        if instruction == "remove_sku":
            self.my_state_machine.change_state(RemoveState(
                self.my_state_machine, message
            ))
        if instruction == "edit_row":
            # DB-31: an admin corrects a stored part's editable columns; never a write
            self.my_state_machine.change_state(EditState(self.my_state_machine, message))
            return
        if instruction == "update_sku":
            self.my_state_machine.change_state(UpdateState(
                self.my_state_machine, message
            ))

    def __mqtt_watchdog(self):
        '''a simple process that checks the state of the client and 
        reconnects if the beoker disconnects due to being idle'''
        if self.my_state_machine.mqtt_client.is_connected: return
        logger.warning("Mqtt client disconnected, reconnecting")
        self.my_state_machine.mqtt_client.connect()
