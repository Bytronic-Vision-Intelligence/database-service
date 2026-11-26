from .base_functions.state import State
from .publish_state import PublishState
from dependencies.mqtt.mqtt_functions import MQTTClient
from dependencies.database_actions.sqlite_database_actions import SqliteDatabaseActions
from dependencies.mqtt.topic import check_for_messages
from logging import info
from json import dumps

def result_rows(search_results, result_columns) -> list:
    """Values of the configured result columns for each matched row."""
    if not isinstance(search_results, dict):
        return []
    columns = list(result_columns or [])
    rows = []
    for row in search_results.values():
        if not isinstance(row, dict):
            continue
        rows.append({column: row.get(column) for column in columns})
    return rows


def search_failure_payload(components=None, table=None) -> dict:
    """Message published when a search finds no product or cannot run.

    ``components`` is every result column, so a miss still names the full catalog.
    ``table`` is the table that was searched, when the request named one.
    """
    payload = {
        "matches_found": 0,
        "results": [],
        "components": list(components or []),
    }
    if table:
        payload["database_table"] = str(table)
    return payload


class SearchState(State):
    '''A state to control search behaviour for a database'''
    def __init__(self, state_machine, message, state_id = "Search State"):
        super().__init__(state_machine, state_id)
        self.message = message

    def tick(self):
        '''collects data from a set of blocking subscribers defined by the config (subscribe no trigger)
        and creates a database search query from the details. restults are published to the appropriate MQTT topics'''
        results = None
        try:
            search_data = self.message
            for subscriber in self.my_state_machine.blocking_subscribers:
                search_data.update(check_for_messages(subscriber))

            results = self._fuzzy_search_database(
                self.my_state_machine.mqtt_client, 
                search_data, 
                self.my_state_machine.database, 
                self.my_state_machine.search_headers,
                self.my_state_machine.database["threshold"]
            )

        except Exception as e:
            info(f"Error : {self.my_state_machine.service_id} fuzzy search failed: {e}")
            print(f"Error : {self.my_state_machine.service_id} fuzzy search failed: {e}")
            self._publish_failure()

        if results != None:
            self.my_state_machine.change_state(
                PublishState(self.my_state_machine, results)
            )
            return

        from .idle_state import IdleState
        self.my_state_machine.change_state(IdleState(self.my_state_machine))

    def _publish_failure(self):
        """Tell listeners the product was not found, including when the query errors."""
        client = getattr(self.my_state_machine, "mqtt_client", None)
        output = getattr(self.my_state_machine, "service_output", None)
        topic = getattr(output, "topic", None) if output is not None else None
        if client is None or not topic:
            return
        table = ""
        if isinstance(self.message, dict):
            table = str(self.message.get("database_table") or "")
        try:
            client.publish(topic, dumps(search_failure_payload(self._component_names(), table)))
        except Exception as publish_error:
            info(f"Error : failed to publish search failure: {publish_error}")

    def _fuzzy_search_database(self,
        client:MQTTClient, 
        message:dict, 
        db:SqliteDatabaseActions,
        headers,
        threshold:float=0
    ):
        '''performs a fuzzy search on the current database and publishes the results to a given MQTT broker
        Args:
            client: an MQTT client object
            message: a dict containing a search term
            db: a database actions object
        '''
        response = dict()

        if client is None: raise ValueError("Error: client cannot be None")
        if message is None: raise ValueError("Error: message cannot be empty")
        if db is None: raise ValueError("Error: no database object detected")

        database_name = message.get("database_name")
        if database_name == None: raise ValueError(f"Error : database name cannot be None")
        table_name = message.get("database_table")
        if table_name == None: raise ValueError(f"Error : table name cannot be None")

        known = getattr(self.my_state_machine, "tables", None) or {}
        spec = known.get(table_name) if isinstance(known, dict) else None
        if isinstance(spec, dict):
            columns = list(spec.get("columns") or [])
            # An empty searchable list is deliberate: return every row.
            searchable = list(spec.get("searchable_columns") or [])
        else:
            columns = list(self.my_state_machine.headers or [])
            searchable = list(headers or [])
        db[database_name].set_database_map(table_name)
        if not columns:
            columns = list(db[database_name].database_map)
        # PublishState reads these headers for the table that was searched.
        self.my_state_machine.headers = columns

        search_results = db[database_name].search(
            table_name,
            message,
            searchable,
            threshold
        )
        result_columns = list((spec or {}).get("result_columns") or [])
        response["database_table"] = table_name
        response["matches_found"]=len(search_results)
        response["results"] = result_rows(search_results, result_columns)
        response["components"] = result_columns
        client.publish(
            f"{self.my_state_machine.service_output.topic}", 
            dumps(response)
        )
        
        if len(search_results) == 0:return None

        return search_results

    def _component_names(self) -> list:
        """Every configured result column, in table order."""
        names = []
        for spec in (getattr(self.my_state_machine, "tables", None) or {}).values():
            if not isinstance(spec, dict):
                continue
            for column in spec.get("result_columns") or []:
                if column not in names:
                    names.append(column)
        return names