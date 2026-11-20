from queue import Queue, Empty
from .image_bytes_store_class import ImageBytesStoreClass
from .mqtt_functions import start_subscribe_thread
from .new_camera_images_class import LEGACY_FORMAT, NEW_FORMAT, NewCameraImageReceiverClass
from json import loads
from time import monotonic
import logging

logger = logging.getLogger(__name__)

class Topic():
    '''a class to host topics and their associated information making
    it easier to control multiple topics from a list'''
    def __init__(self,broker:dict, details:dict):
        self.broker = broker
        self.name = details["name"]
        self.topic = details["topic"]
        self.is_subscribe = details["is_subscribe"]
        self.is_trigger = details["is_trigger"]
        self.queue = Queue()
        #: camera image bytes sent on <topic>/bytes (publish_bytes), filed by message_id
        self.image_bytes = ImageBytesStoreClass()
        self.thread = None
        self.timeout = details.get("timout", 10)
        #: False for a blocking topic whose data a search does not use (a camera image kept only
        #: for Add New Part): a search then neither waits for it nor reads it
        self.wait_in_search = details.get("wait_in_search", True)
        if not isinstance(self.wait_in_search, bool):
            raise ValueError(f"Error : wait_in_search for topic {self.name} must be true or false")
        #: "legacy" (default): the old camera-service's JSON packet; "new": camera-service-new's
        #: images (shared-memory notice or binary frame), encoded here to the stored format
        self.camera_format = details.get("camera_format", LEGACY_FORMAT)
        if self.camera_format not in (LEGACY_FORMAT, NEW_FORMAT):
            raise ValueError(f"Error : camera_format for topic {self.name} must be {LEGACY_FORMAT} or {NEW_FORMAT}")
        self.new_images = None
        if self.is_subscribe:
            self.__create_listener()

    def __create_listener(self):
        '''creates a listener thread and queue'''
        if self.camera_format == NEW_FORMAT:
            self.new_images = NewCameraImageReceiverClass(self.topic, self.name, self.image_bytes, self.queue)
        self.thread = start_subscribe_thread(
            self.broker["mqtt_ip"], 
            self.broker["mqtt_port"], 
            self.topic, 
            self.queue,
            None,
            image_bytes=self.image_bytes,
            new_images=self.new_images,
        )

    def attach_image(self, message):
        """Swap a camera packet's "image": true/false for its strips' bytes; other messages pass through."""
        return self.image_bytes.attach(message, self.topic, self.timeout)


def check_for_messages(topic:Topic):
    '''Checks the queue for each of the trigger topics and returns the message when any of them have received one
    Args:
        triggers: a dictionary of topics
        is_blocking: a boolean value that controls the blocking functionality
        timout: a float that determines the timout in s
    Returns:
        message: the message received from the trigger as dictionary'''

    if not topic:
        raise ValueError("Error : trigger cannot be empty")
    message = {"image": None}

    if topic.is_subscribe and not topic.is_trigger:
        try:
            return topic.attach_image(loads(topic.queue.get(block = True, timeout=topic.timeout)))
        except Empty:
            logger.warning("No message on %s within %s s", topic.topic, topic.timeout)
        except (ValueError, TypeError) as error:
            logger.warning("Unreadable message on %s: %s", topic.topic, error)

    try:
        message = topic.attach_image(loads(topic.queue.get_nowait()))
    except Empty:
        pass    # nothing waiting: the normal case on every idle tick, so not logged
    except (ValueError, TypeError) as error:
        # one bad message must not stop the service (R3.8)
        logger.warning("Unreadable message on %s: %s", topic.topic, error)

    return message


def discard_waiting(topic:Topic) -> int:
    '''drops every message already queued on a topic, so data nobody read cannot pile up
    Args:
        topic: the topic whose queue is emptied
    Returns:
        the number of messages dropped'''
    dropped = 0
    while True:
        try:
            topic.queue.get_nowait()
        except Empty:
            return dropped
        dropped += 1


def check_for_matching_message(topic:Topic, message_id:str=None):
    '''Waits on a blocking topic for the message captured for this instruction, discarding any
    left over from earlier instructions so a cycle never searches with a previous cycle's data
    Args:
        topic: a blocking (subscribe, not trigger) topic
        message_id: the message_id of the instruction being served, None reads the next message
    Returns:
        message: the matching message as a dictionary, or {"image": None} on timeout'''
    if message_id is None:
        return check_for_messages(topic)

    deadline = monotonic() + topic.timeout
    while True:
        remaining = deadline - monotonic()
        if remaining <= 0:
            logger.warning("No message for %s on %s within %s s", message_id, topic.topic, topic.timeout)
            return {"image": None}
        try:
            message = loads(topic.queue.get(block = True, timeout=remaining))
        except Empty:
            continue
        if message.get("message_id") == message_id:
            return topic.attach_image(message)   # only the packet used waits for its bytes
        logger.info("Discarding stale message %s on %s, waiting for %s", message.get('message_id'), topic.topic, message_id)
