from .base_functions.state import State
from .publish_state import PublishState
from dependencies.mqtt.mqtt_functions import MQTTClient
from dependencies.database_actions.sqlite_database_actions import SqliteDatabaseActions
from dependencies.database_actions.profile_match import filter_by_profile, select_by_profile
from dependencies.mqtt.topic import check_for_matching_message, discard_waiting
from json import dumps
import logging

logger = logging.getLogger(__name__)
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
                if not subscriber.wait_in_search:
                    # data the search does not use (e.g. images kept for Add New Part): don't wait
                    # for it, and drop what has queued so it cannot pile up between Add New Parts
                    discard_waiting(subscriber)
                    continue
                search_data.update(check_for_matching_message(subscriber, self.message.get("message_id")))

            missing = [column for column in self.my_state_machine.search_headers if search_data.get(column) is None]
            if missing:
                # usually the measuring service did not answer in time, e.g. just after start-up
                logger.error(
                    "Search for instruction %s skipped: no %s received",
                    self.message.get("message_id"), ", ".join(missing),
                )
                self.__return_idle()
                return

            results = self._fuzzy_search_database(
                self.my_state_machine.mqtt_client, 
                search_data, 
                self.my_state_machine.database, 
                self.my_state_machine.search_headers,
                self.my_state_machine.database["threshold"]
            )

        except Exception as e:
            logger.error("%s search failed: %r", self.my_state_machine.service_id, e)

        if results != None:
            self.my_state_machine.change_state(
                PublishState(self.my_state_machine, results)
            )
            return

        self.__return_idle()

    def __return_idle(self):
        from .idle_state import IdleState
        self.my_state_machine.change_state(IdleState(self.my_state_machine))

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
        
        if message.get("outline_at_edge"):
            # a cut outline reads a short perimeter and radius, so it is searched as a smaller plate: in the
            # 800-item run (2026-12-07/08) it was the first cause of 146 of 236 misses (story CH-DEP-01)
            if db.get("refuse_cut_outline"):
                logger.info("Search for instruction %s refused: plate outline at the %s edge of the depth region",
                            message.get("message_id"), ", ".join(message.get("edge_sides") or []))
                client.publish(
                    f"{self.my_state_machine.service_output.topic}",
                    dumps({"matches_found": 0, "message_id": message.get("message_id"),
                           "empty_reason": "outline_at_edge", "edge_sides": message.get("edge_sides") or []})
                )
                return None
            logger.warning("Search for instruction %s: plate outline at the %s edge of the depth region, "
                           "its size may read short", message.get("message_id"),
                           ", ".join(message.get("edge_sides") or []))

        profile_match = db.get("profile_match")
        in_tolerance = None   # references inside the tolerances before the profile step (with profile_match)
        if profile_match is None:
            search_results = db[database_name].search(
                table_name,
                message,headers,
                threshold,
                db.get("max_results"),
                db.get("result_columns"),
                db.get("search_order")
            )
        else:
            # every result within tolerance, so references the profile leaves out do not shorten the
            # list below max_results; filter_by_profile then keeps the nearest max_results
            search_results = db[database_name].search(
                table_name,
                message,headers,
                threshold,
                None,
                db.get("profile_columns") or db.get("result_columns"),
                db.get("search_order")
            )
            in_tolerance = len(search_results)
            # "select" (CH-SRCH-03a) keeps the nearest profiles instead of dropping those over max_rms_mm
            choose = select_by_profile if profile_match["mode"] == "select" else filter_by_profile
            search_results = choose(
                search_results, message, profile_match, db.get("max_results"), db.get("profile_drop", ())
            )
        max_results = db.get("max_results")
        if max_results and len(search_results) >= max_results and db.get("full_list_warning", True):
            # a full list can hide the right part: at Churchill (2026-12-02) trials 70, 71 and 126 matched
            # 14-23 references by size and the right one ranked 9th or 10th, so colour showed nothing
            logger.warning(
                "Search for instruction %s filled max_results (%d): more references may fit, and the right "
                "one may have been left out; narrower tolerances or profile_match shorten the list",
                message.get("message_id"), max_results,
            )
        response["matches_found"]=len(search_results)
        # which press this answers, so a "nothing found" can be matched to the press that asked
        response["message_id"]=message.get("message_id")
        if not search_results:
            # why nothing came back, so the screen can say it (story CH-SRCH-01): no reference of this
            # size, or references of this size that profile_match removed
            if in_tolerance:
                response["empty_reason"] = "profile"
                response["profile_removed"] = in_tolerance
            else:
                response["empty_reason"] = "size"
        client.publish(
            f"{self.my_state_machine.service_output.topic}", 
            dumps(response)
        )
        
        if len(search_results) == 0:return None

        return search_results
