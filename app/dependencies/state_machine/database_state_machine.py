from .base_functions.state_machine import StateMachine
from .idle_state import IdleState
from dependencies.mqtt.topic import Topic
from dependencies.mqtt.mqtt_functions import MQTTConfig, MQTTClient
from dependencies.database_actions.sqlite_database_actions import SqliteDatabaseActions

class DatabaseStateMachine(StateMachine):
    '''A state machine to control database functions'''
    def __init__(self, config:dict):
        super().__init__()
        self.service_id = config.get("service_id", "database_1")
        self.mqtt_client = self.__create_mqtt_client(config)
        self.topics = self.__create_topic_listeners(config)
        self.database, self.headers, self.search_headers, self.tables = self.__setup_database(config)
        self.ui_request = self.__get_topic(self.topics,"ui_request")
        self.api_request = self.__get_topic(self.topics, "api_request")
        self.results_write = self.__get_topic(self.topics, "results_write")
        self.service_output = self.__get_topic(self.topics, "database_output")
        self.blocking_subscribers = self.__get_blocking_subscribers(self.topics)
        self.state = IdleState(self)

    def publish_message(
            self, 
            payload = any, 
            topic = None, 
            is_many:bool = False
        ):
        '''publishes a message using the connected client
        Args:
            payload: this can be a list of dicts for many or a string
            topic: this is the topic if sending single items
            is_many: a selector to choose the type of publish to use'''
        if is_many: 
            self.mqtt_client.publish_many(payload)
            return
        self.mqtt_client.publish(topic, payload)


    @staticmethod
    def __create_topic_listeners(config:dict):
        '''creates a set of listeners for the given topics and adds
        qeueue objects to the dictionary as well as reference to the thread
        '''
        broker = config.get('mqtt')
        topics = broker.get("topics")
        topic_list = {}
        for topic in topics:
            topic_new = Topic(broker, topic)
            topic_list[f"{topic.get('name')}"] = topic_new
        return topic_list

    @staticmethod
    def __create_mqtt_client(config:dict):
        '''creates an mqtt client object from the config'''
        mqtt = config.get("mqtt")
        
        mqtt_config = MQTTConfig(
            host=mqtt["mqtt_ip"], 
            port=mqtt["mqtt_port"]
        )
        client = MQTTClient(mqtt_config)
        client.connect()
        return client

    @staticmethod
    def __setup_database(client:dict):
        '''used to setup a database'''
        service = client.get("service")
        database = service.get("database")
        db = {database["database_name"]: SqliteDatabaseActions(
            database_location=database["file_location"]
        )}
        tables = {}
        for table in database.get("tables") or []:
            name = table.get("database_table")
            if not name:
                continue
            tables[name] = {
                "columns": list(table.get("columns") or []),
                "searchable_columns": list(table.get("searchable_columns") or []),
                "result_columns": list(table.get("result_columns") or []),
            }
        table_name = database["tables"][0]["database_table"]
        headers = tables[table_name]["columns"]
        search_headers = tables[table_name]["searchable_columns"]
        print(headers)
        actions = db[database["database_name"]]
        if not actions.check_table_exists(table_name):
            raise ConnectionError(f"Error : Could not connect to table {table_name}")
        actions.set_database_map(table_name)
        db["threshold"]=database.get("search_threshold",0)
        return db, headers, search_headers, tables

    @staticmethod
    def __get_topic(topic_dict:dict, topic_name:str)-> Topic:
        '''returns the topic associated with the key value
        Args:
            topic_dict: a dictionary of topics, one value needs to be "name"
            topic_name: the name to search within the topic list
        Returns:
            the topic object accosiated with the name
        '''
        return topic_dict.get(topic_name)

    @staticmethod
    def __get_blocking_subscribers(topics):
        '''returns a list of topics that are not triggers and will block
        functionality until data is received
        Args:
            config: the microservice config containing a correctly formatted topics section
        returns
            a list of topics
        '''
        blocking_subscribers = []
        for topic in topics:
            topic = topics.get(topic)
            if not topic.is_subscribe or topic.is_trigger: continue
            blocking_subscribers.append(topic)
        return blocking_subscribers

