from .base_functions.state import State
from .search_state import SearchState
from .write_state import WriteState
from .insert_state import InsertState
from .remove_state import RemoveState
from .update_state import UpdateState
from dependencies.mqtt.mqtt_functions import *
from dependencies.mqtt.topic import check_for_messages

class IdleState(State):
    '''A state to control the idle process'''
    def __init__(self, state_machine, state_id = "Idle State"):
        super().__init__(state_machine, state_id)

    def tick(self):
        '''Waits for a message to be received from the UI, then switches to the appropriate
        state based on the given command found under the database_instruction key'''
        self.__mqtt_watchdog()
        message = self.__next_instruction()
        if message is None: return
        instruction = message.get("database_instruction")
        if instruction == None: return

        if instruction == "search_database":
            self.my_state_machine.change_state(SearchState(
                self.my_state_machine, message
            ))
        if instruction == "write_database":
            self.my_state_machine.change_state(WriteState(
                self.my_state_machine, message
            ))
        if instruction == "insert_row":
            self.my_state_machine.change_state(InsertState(
                self.my_state_machine, message
            ))
        if instruction == "remove_sku":
            self.my_state_machine.change_state(RemoveState(
                self.my_state_machine, message
            ))
        if instruction == "update_sku":
            self.my_state_machine.change_state(UpdateState(
                self.my_state_machine, message
            ))

    def __next_instruction(self):
        '''Return the next UI or API request that carries a database instruction.'''
        message = check_for_messages(self.my_state_machine.ui_request)
        if isinstance(message, dict) and message.get("database_instruction"):
            return message
        api_request = getattr(self.my_state_machine, "api_request", None)
        if api_request is not None and not api_request.queue.empty():
            message = check_for_messages(api_request)
            if isinstance(message, dict) and message.get("database_instruction"):
                return message
        results_write = getattr(self.my_state_machine, "results_write", None)
        if results_write is None or results_write.queue.empty():
            return None
        message = check_for_messages(results_write)
        if isinstance(message, dict) and message.get("database_instruction"):
            return message
        return None

    def __mqtt_watchdog(self):
        '''a simple process that checks the state of the client and 
        reconnects if the beoker disconnects due to being idle'''
        if self.my_state_machine.mqtt_client.is_connected: return
        print("Info : mqtt client disconnected, reconnecting")
        self.my_state_machine.mqtt_client.connect()