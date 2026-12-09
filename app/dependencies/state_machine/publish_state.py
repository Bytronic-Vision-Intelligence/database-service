from .base_functions.state import State
from mqtt_client import MQTTConnectionError
from dependencies.mqtt.mqtt_functions import packetise_results
from dependencies.mqtt.binary_publish_functions import publish_with_image_bytes
from time import sleep
from sys import getsizeof
import logging

logger = logging.getLogger(__name__)
class PublishState(State):
    ''''''
    def __init__(self, state_machine,data:dict, state_id = "Publish State"):
        super().__init__(state_machine, state_id)
        self.data = data

    def enter(self):
        super().enter()
        if not self.my_state_machine.mqtt_client.is_connected:
            self.my_state_machine.mqtt_client.connect()
        return

    def tick(self):
        ''''''
        
        packet_list = packetise_results(
            self.data,
            published_columns(self.my_state_machine.headers, self.data),
            self.my_state_machine.service_output.topic
        )
        for packet in packet_list or []:
            packet["payload"]["message_id"] = self.my_state_machine.message_id

        if packet_list == None: self.__return_idle()
        self.publish_list(packet_list)

        self.__return_idle()

    def __return_idle(self):
        from .idle_state import IdleState
        self.my_state_machine.change_state(
            IdleState(self.my_state_machine)
        )

    def publish_list(self, packet_list:list):
        '''publishes a list of packets to a given set of topics while validating each publication
        to overcome disconnect issues
        Args:
            packet_list: a list of packets and their associated dictionary of data
        '''
        for packet in packet_list:
            payload = packet.get("payload")
            topic = packet.get("topic")
            payload.pop("depth_data", None)
            packet_size = getsizeof(
                payload
            )
            logger.debug("Packet size %s B", packet_size)
            if not self.my_state_machine.mqtt_client.is_connected:
                self.my_state_machine.mqtt_client.connect()
            try:
                # stored images go out as bytes on <topic>/bytes, the packet flags them (R6.6)
                publish_with_image_bytes(self.my_state_machine.mqtt_client, topic, payload)
                # sleep(1)
                logger.info("Successfully published packet %s", topic)
            except Exception as e:
                packet_list.append(packet)
                logger.error("Failed to publish packet %s error: %s", topic, e)
                logger.info("Broker connection state: %s", self.my_state_machine.mqtt_client.is_connected)


#: keys a search adds to its results beside the table's columns: profile_match "select" (CH-SRCH-03a) gives each
#: reference its profile_rms, which object-matching's combine_profile scores
RESULT_EXTRAS = ("profile_rms",)


def published_columns(headers: list, results) -> list:
    '''the table's columns, plus any RESULT_EXTRAS a result carries (unchanged when none does)'''
    rows = results.values() if isinstance(results, dict) else ()
    extras = [key for key in RESULT_EXTRAS if key not in headers and any(key in row for row in rows if isinstance(row, dict))]
    return list(headers) + extras
