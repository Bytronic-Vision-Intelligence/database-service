from .base_functions.state_machine import StateMachine
from .idle_state import IdleState
from dependencies.mqtt.topic import Topic
from dependencies.mqtt.mqtt_functions import MQTTConfig, MQTTClient
from dependencies.database_actions.sqlite_database_actions import SqliteDatabaseActions
from dependencies.database_actions.profile_match import parse_profile_match
from dependencies.reference_scans import ReferenceScans, parse_reference_scans
from dependencies.edit_row import parse_editable_columns
from types import SimpleNamespace
import logging

logger = logging.getLogger(__name__)

class DatabaseStateMachine(StateMachine):
    '''A state machine to control database functions'''
    def __init__(self, config:dict):
        super().__init__()
        self.service_id = config.get("service_id", "database_1")
        self.mqtt_client = self.__create_mqtt_client(config)
        self.topics = self.__create_topic_listeners(config)
        self.database, self.headers, self.search_headers = self.__setup_database(config)
        self.ui_request = self.__get_topic(self.topics,"hmi_request")
        self.service_output = self.__get_topic(self.topics, "database_output")
        self.blocking_subscribers = self.__get_blocking_subscribers(self.topics)
        # opt-in (CH-REF-01a, dependencies.reference_scans): Add New Part stores the mean of agreeing scans, and
        # answers each press on the reference_status topic when the config has one
        settings = parse_reference_scans(config.get("service", {}).get("database", {}).get("reference_scans"))
        self.reference_scans = ReferenceScans(settings) if settings else None
        self.reference_status = self.__get_topic(self.topics, "reference_status")
        # opt-in per table (DB-31, dependencies.edit_row): the columns an admin may correct with edit_row,
        # answered on the edit_status topic (configured, or <project>/database/<service_id>/edit_status)
        tables = config.get("service", {}).get("database", {}).get("tables", [])
        self.editable_columns = parse_editable_columns(tables)
        self.edit_status = self.__get_topic(self.topics, "edit_status") or SimpleNamespace(
            topic=f"{config.get('project', 'project')}/database/{self.service_id}/edit_status")
        # message_id of the instruction being served, echoed on the results it produces
        self.message_id = None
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
        table_name = database["tables"][0]["database_table"]
        headers = database["tables"][0]["columns"]
        search_headers = database["tables"][0]["searchable_columns"]
        logger.debug("Searchable headers %s", headers)
        if not db[database["database_name"]].check_table_exists(table_name):
            raise ConnectionError(f"Error : Could not connect to table {table_name}")
        db[database["database_name"]].set_database_map(table_name)
        # per-column tolerances win over the single percentage, and every searchable column needs one
        tolerances = database.get("search_tolerances")
        if tolerances is not None:
            missing = [column for column in search_headers if column not in tolerances]
            if missing:
                raise ValueError(f"Error : search_tolerances has no entry for {missing}")
            for column in search_headers:
                SqliteDatabaseActions._tolerance(column, 1.0, tolerances)  # fail at start-up, not mid-search
        db["threshold"]=tolerances if tolerances is not None else database.get("search_threshold",0)
        if search_headers and db["threshold"]:
            # once per database: without it every search reads every plate's images
            db[database["database_name"]].create_search_index(table_name, search_headers)
        # the most plates a search returns, nearest first; match object-matching's match_count
        db["max_results"]=database.get("max_results")
        # log a warning when a search fills max_results (default on); false keeps the log quiet where full
        # lists are normal (Churchill 2026-12-09: every large plate fills the list once references are whole)
        db["full_list_warning"]=database.get("full_list_warning", True)
        if not isinstance(db["full_list_warning"], bool):
            raise ValueError("Error : database.full_list_warning must be true or false")
        # opt-in (story CH-DEP-01): do not search a plate whose outline depth-analysis flagged as cut off at the
        # region's edge (image_options.edge_check); say so instead, so the operator re-centres it. Default off
        db["refuse_cut_outline"]=database.get("refuse_cut_outline", False)
        if not isinstance(db["refuse_cut_outline"], bool):
            raise ValueError("Error : database.refuse_cut_outline must be true or false")
        db["search_order"]=parse_search_order(database.get("search_order"), search_headers, db["threshold"])
        # the columns a search result carries (default: every column); leaving out an image
        # nobody reads saves reading that BLOB for every match
        result_columns = database["tables"][0].get("result_columns")
        if result_columns is not None:
            table_columns = db[database["database_name"]].database_map
            if not isinstance(result_columns, list) or not result_columns:
                raise ValueError("Error : result_columns must be a non-empty list of column names")
            known = {column.lower() for column in table_columns}   # SQLite column names ignore case
            unknown = [column for column in result_columns if str(column).lower() not in known]
            if unknown:
                raise ValueError(f"Error : result_columns {unknown} are not columns of {table_name}")
        db["result_columns"]=result_columns
        # opt-in: compare radial depth profiles after the search (database_actions.profile_match)
        db["profile_match"]=parse_profile_match(database.get("profile_match"), db[database["database_name"]].database_map)
        db["profile_columns"]=None
        db["profile_drop"]=()
        if db["profile_match"] is not None and result_columns is not None:
            # the comparison needs both columns; ones the results would not carry are read, then dropped
            needed = [db["profile_match"]["column"], db["profile_match"]["radius_column"]]
            chosen = [str(column).lower() for column in result_columns]
            extra = [column for column in needed if column.lower() not in chosen]
            db["profile_columns"]=result_columns + extra
            db["profile_drop"]=tuple(extra)
        return db, headers, search_headers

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


def parse_search_order(search_order, search_headers: list, threshold) -> list:
    '''service.database.search_order: absent = rank results by every searched column (as always), or a
    non-empty list of searched, non-exact columns to rank by (nearest first), e.g. [depth]
    Raises:
        ValueError at start-up for anything else'''
    if search_order is None:
        return None
    if not isinstance(search_order, list) or not search_order or not all(isinstance(c, str) for c in search_order):
        raise ValueError(f"Error : search_order must be a non-empty list of column names, not {search_order!r}")
    not_searched = [column for column in search_order if column not in search_headers]
    if not_searched:
        raise ValueError(f"Error : search_order {not_searched} are not searchable_columns")
    exact = [column for column in search_order if isinstance(threshold, dict) and threshold.get(column) == {"exact": True}]
    if exact:
        raise ValueError(f"Error : search_order {exact} are exact-match columns, which do not rank")
    return list(search_order)
