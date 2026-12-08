from abc import ABC, abstractmethod
import uuid
import logging

logger = logging.getLogger(__name__)

class DatabaseActions(ABC):
    '''a base class containing database connections and actions
    Parameters:
        host: the host address of the server
        user: the username for server connection
        password: the password for server connection
        database_name: the name of the target database
    '''
    @abstractmethod
    def __init__():
        pass

    @abstractmethod
    def set_database_map(self, table):
        pass

    @abstractmethod
    def _connect(self):
        pass
    
    @abstractmethod
    def _map_to_database(self, query):
        pass

    @abstractmethod
    def _map_from_database(self, result, map, headers):
        pass

    @abstractmethod
    def _map_remove_row(self, query):
        pass

    def execute_query(self, query, parameters=None):
        '''executes a queory to the connected server and database
        Args:
            query: a string containing a valid sql query
        '''
        if query is None or query == "":
            raise ValueError("query cannot be empty")
        
        cursor = self.connection.cursor()
        try:
            if type(parameters) == str: parameters = (parameters,)
            cursor.execute(query, parameters)
            self.connection.commit()
            logger.debug("Query successful")
            return cursor.fetchall()
        except Exception as err:
            raise ConnectionError(f"Error: execute_query '{err}'")

    def _disconnect(self):
        '''disconnects from the current database/server'''
        if not self.connection is None:
            self.connection.disconnect()

    def add_sku(self,database_table, sku:dict, headers:list):
        '''Adds a new sku to a database table.
        Args:
            database_table: a string containing the name of the database table to update
            sku: a dictionary containing the sku data relevent to the database
            headers: the headers to fit the data into, these must match the keys in the dict
        '''
        query, parameters = self._map_to_database(sku, database_table, headers)
        logger.debug("Database actions - data mapped")
        self.execute_query(f"INSERT INTO {query}", parameters)

    def delete_sku(self, database_table:str, data:any, header:str):
        '''removes an item from the given table using a header and data
        if the item is not in the database returns nothing
        Args:
            database_table: the table to target as a string
            data: a peice of data to remove the row by
            header: the header to search and remove from
        '''
        query, parameters = self._map_remove_row(database_table, header, data)
        logger.debug("Database actions - data mapped")
        if query == database_table: 
            raise ValueError(f"Error : this will delete entire table!")
        self.execute_query(f"DELETE FROM {query}", parameters)

    def update_sku(self, database_table, sku:dict, headers:list):
        '''updates a database entry, retaining keys
        Args:
            database_table: a string containing the name of the database table to update
            sku: a dictionary containing the sku data relevent to the database
            headers: the headers to fit the data into, these must match the keys in the dict
        '''
        # a copy: the caller's list is the state machine's, shared with every later insert
        headers = [header for header in headers if header != "id"]

        query, parameters = self._map_update_sku(
            database_table,
            sku,
            headers
        )
        if query is None:
            logger.info("Nothing to update for sku %s", sku.get('sku'))
            return
        logger.debug("Database actions - data mapped")
        self.execute_query(query, parameters)

    def _map_update_sku(self, database_table, sku:dict, headers:list):
        '''creates an update queory based on the given keys
            Args:
            database_table: a string containing the name of the database table to update
            sku: a dictionary containing the sku data relevent to the database
            headers: the headers to fit the data into, these must match the keys in the dict
        '''
        pass

    def search(
            self, 
            database_table:str, 
            search_details:dict,
            headers:list,
            threshold:float = 0,
            max_results:int = None,
            result_columns:list = None,
            order_columns:list = None):
        '''Performs a search on a database table based on a set list of comumns and their associated data
        Args:
            database_table: a string value containing the database table that will be targeted for the search
            search_details: a ditcionary containing the search details
            max_results: with a threshold, return at most this many, nearest first
            result_columns: the columns each result carries; None returns every column
            order_columns: with a threshold, the columns that rank the results nearest first; None ranks by
                every searched column
        Returns:
            search_results: a dictionary of results from the server
        '''
        if threshold == 0:
            search_term, parameters = self._construct_search_query(
                search_details, 
                database_table, 
                headers,
                result_columns
            )
        else:
            search_term, parameters = self._construct_fuzzy_search_query(
                search_details, 
                database_table, 
                threshold,
                headers,
                max_results,
                result_columns,
                order_columns
            )
        query = f"{search_term}"

        results = self.execute_query(query, parameters)
        try:
            results = self._map_from_database(results, result_columns or self.database_map)
        except Exception as e:
            logger.error("Unable to map data from database: %s", e)
        return results

    def check_exists(self, header:str, data_entry:any, table:str):
        '''searches the database using a given header and data entry to 
        determine if it already exists in the database
        Args:
            header: the header to search as a string
            data_entry: the data to find in the database
            table: the table to search
        Returns:
            a boolean result
        '''
        search_term, parameters = self._search_single_column(header,data_entry, table)
        query = f"{search_term}"
        results = self.execute_query(query, parameters)
        if len(results)>0:return True
        return False

    def delete_sku(self, database_table:str, data:any, header:str):
        '''removes an item from the given table using a header and data
        if the item is not in the database returns nothing
        Args:
            database_table: the table to target as a string
            data: a peice of data to remove the row by
            header: the header to search and remove from
        '''
        query, parameters = self._map_remove_row(database_table, header, data)
        logger.debug("Database actions - data mapped")
        if query == database_table: 
            raise ValueError(f"Error : this will delete entire table!")
        self.execute_query(f"DELETE FROM {query}", parameters)

    def _generate_uid(self):
            '''returns a unique identifier'''
            uid = str(uuid.uuid4())
            logger.debug("UID generated %s", uid)
            return uid
