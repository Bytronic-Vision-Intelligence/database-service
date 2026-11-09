from .base_functions.state import State
from dependencies.database_actions.mysql_database_actions import MysqlDatabaseActions
from dependencies.mqtt.topic import check_for_matching_message
from dependencies.image_storage_functions import image_to_storage
from datetime import datetime
import logging

logger = logging.getLogger(__name__)

class WriteState(State):
    '''A state to control writing data to a database'''
    def __init__(
            self, 
            state_machine, 
            message,
            state_id = "Write State"
        ):
        super().__init__(state_machine, state_id)
        self.message = message

    def tick(self):
        '''checks to see if the SKU is already in the database, if it is exits the process
        otherwise writes the data from the topics listed in the config to the database
        using the name of the topics as the header
        '''
        from .idle_state import IdleState
        db:MysqlDatabaseActions = self.my_state_machine.database
        write_data = self.message

        is_duplicate = self.my_state_machine.database[
            self.message.get("database_name")
        ].check_exists(
            "sku",write_data["sku"],
            self.message.get("database_table")
        )

        if is_duplicate: 
            logger.info("Sku %s already exists, updating it", write_data['sku'])
            self.__move_to_write(self.message)
            return

        for subscriber in self.my_state_machine.blocking_subscribers:
            subscriber_data=check_for_matching_message(subscriber, self.message.get("message_id"))
            if "image" in subscriber_data:
                 subscriber_data[subscriber.name] = image_to_storage(subscriber_data.pop("image"), subscriber.name)
            subscriber_data["date_added"] = datetime.now()
            write_data.update(subscriber_data)

        try:
            db[ self.message.get("database_name")].add_sku(
                self.message.get("database_table"), 
                write_data,
                self.my_state_machine.headers
            )

            logger.info("Data added to database %s, %s", write_data.get('database_name'), write_data.get('destination'))
        except Exception as e:
            logger.error("Error transmitting data to database %s", e)

        self.my_state_machine.change_state(IdleState(self.my_state_machine))

    def __move_to_write(self, message):
        from .update_state import UpdateState
        self.my_state_machine.change_state(UpdateState(self.my_state_machine, self.message))
