import re
import sqlite3

from .database_actions import DatabaseActions

# Several database-service instances can write one SQLite file (Dunbia Line 4: seal_width_results
# and thermal_tray_results in dunbia_seal.db). sqlite3's default 5 s wait for the other writer
# ran out on site (2026-11-23 "database is locked" -> the service exited), so wait longer, and use
# WAL so a reader never blocks a writer.
BUSY_TIMEOUT_S = 30


class SqliteDatabaseActions(DatabaseActions):
    def __init__(self, database_location):
        self.database_name = database_location
        self.connection = self._connect(database_location)
        self._indexed = set()   # (table, column) pairs given an index for check_exists

    def _connect(self, database_location):
        '''Overrides the base connect class with sqlite commands for local database functionality'''
        connection = None
        try:
            connection = sqlite3.connect(database_location, timeout=BUSY_TIMEOUT_S)
            connection.execute("PRAGMA journal_mode=WAL;")
        except Exception as e:
            raise ConnectionError(f"Unable to connect to database: {e}")
        return connection

    def _ensure_index(self, table, header):
        '''check_exists searches one column on every write; without an index that is a scan of
        the whole table, slower as the table grows and holding the file the whole time.'''
        if (table, header) in self._indexed:
            return
        if not all(re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", name) for name in (table, header)):
            return
        try:
            # an index that already starts with this column (e.g. made by hand on site) will do
            indexes = self.connection.execute(f"PRAGMA index_list({table});").fetchall()
            covered = any(
                (self.connection.execute(f"PRAGMA index_info({index[1]});").fetchall() or [(0, 0, None)])[0][2]
                == header for index in indexes)
            if not covered:
                self.connection.execute(f"CREATE INDEX IF NOT EXISTS idx_{table}_{header} ON {table} ({header});")
                self.connection.commit()
            self._indexed.add((table, header))
        except sqlite3.Error as err:   # no such table yet, ...: search without it, try again next time
            print(f"Warning: no index on {table}.{header}: {err}", flush=True)

    def delete_older_than(self, table, column, cutoff, limit):
        '''Deletes up to ``limit`` rows of ``table`` whose ``column`` (a sortable time text) is
        before ``cutoff``. Returns the rows deleted (fewer than ``limit``: none older left).
        Rows with no time (NULL) are kept.'''
        if not all(re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", name) for name in (table, column)):
            raise ValueError(f"bad table / column name: {table!r}, {column!r}")
        self._ensure_index(table, column)
        cursor = self.connection.execute(
            f"DELETE FROM {table} WHERE rowid IN "
            f"(SELECT rowid FROM {table} WHERE {column} < ? LIMIT ?);", (cutoff, int(limit)))
        self.connection.commit()
        removed = cursor.rowcount
        return removed

    def set_database_map(self, table):
        '''simple setter that sets the database map
        Args:
            map: a dict of column headers'''
    
        query = """SELECT name FROM pragma_table_info(?);"""
        table_columns = self.execute_query(query, (table,))
        self.database_map = [column[0] for column in table_columns]

    def check_table_exists(self, table_name:str):
        '''checks to see if a table exists and returns a boolean value depending on the result
        Args:
            table_name: a string containing the name of the table
        '''
        query = """
            SELECT EXISTS (
                SELECT 1
                FROM sqlite_master
                WHERE type = 'table'
                AND name = ?
            )
        """

        cursor = self.connection.cursor()
        try:
            cursor.execute(query, (table_name,))
            return bool(cursor.fetchone()[0])
        except sqlite3.Error as err:
            raise ConnectionError(f"Error: '{err}'") from err
        finally:
            cursor.close()

    def _search_single_column(self, header, data, table):
        '''creates a search queory for a single column
        Args:
            header: the header to search as a string
            data_entry: the data to find in the database
            table: the table to search
        Returns:
            a string query
        '''
        self._ensure_index(table, header)
        query = f"SELECT * FROM {table} WHERE ({header}) = (?);"
        parameters = data
        return query, parameters
    
    def _construct_search_query(
            self, 
            terms:dict, 
            database_table:str,
            headers:list
        ):
        '''creates a search queory from a dictionary of terms
        Args:
            terms: a dictionary of terms to be used for the search
        Returns:
            query: a string containing the correctly formatted queory
            parameters: a list of parameters
        '''
        
        fields = headers
        if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", database_table):
            raise ValueError("Invalid database table name")
        if not fields:
            raise ValueError("No data fields supplied")
        if any(not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", field) for field in fields):
            raise ValueError("Invalid database column name")

        columns = ", ".join(fields)
        placeholders = ", ".join(["?"] * len(fields))
        query = f"SELECT * FROM {database_table} WHERE ({columns}) = ({placeholders});"
        parameters = tuple(terms[field] for field in fields)
        return query, parameters

    def _construct_fuzzy_search_query(
            self, 
            terms:dict, 
            database_table:str, 
            threshold:int, 
            headers:list
        ):
        '''creates a search queory from a dictionary of terms
        Args:
            terms: a dictionary of terms to be used for the search'''
        
        fields = headers
        if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", database_table):
            raise ValueError("Invalid database table name")
        if not fields:
            raise ValueError("No data fields supplied")
        if any(not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", field) for field in fields):
            raise ValueError("Invalid database column name")

        if threshold < 0:
            raise ValueError("Threshold must be non-negative")

        conditions = [
            f"ABS({field} - ?) <= ?"
            for field in fields
        ]

        query = f"""
            SELECT *
            FROM {database_table}
            WHERE {" AND ".join(conditions)}
        """.strip()

        parameters = tuple(
            value
            for field in fields
            for value in (terms[field], terms[field]*(threshold/100))
        )

        return query, parameters

    def create_table(self, table_name:str, database_columns:dict):
        '''Creates a table within a given database - non functioning, add chore to fix this
        Args:
            table_name: a string with the tables name
            database_columns: a database containing the headers used for the database columns
        '''
        query = "CREATE TABLE ? ("
        table_column_string = f"? ?,"
        table_details = []
        for column in database_columns:
            table_details.append(column, type(database_columns[column]))
            query += table_column_string
        query += ");"

        cursor = self.connection.cursor()
        try:
            cursor.execute(query, (table_details))
        except sqlite3.Error as err:
            raise self.connection(f"Error creating table : {err}") from err
        finally:
            cursor.close()

    def _map_to_database(self, data:dict[str, any], table, include_headers:dict):
        '''converts a dictionary into a valid format to be sent to an sql server based on the database structure
        Args:
            data: a dictionary containing the comumn name as key and the data as data
        Returns:
            query: a string formatted correctly as an sql request
        '''

        data["id"] = self._generate_uid()
        
        fields =include_headers
        print(f"Info : Headers: {fields}")

        if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", table):
            raise ValueError("Invalid database table name")
        if not fields:
            raise ValueError("No data fields supplied")
        if any(not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", field) for field in fields):
            raise ValueError("Invalid database column name")

        columns = ", ".join(fields)
        placeholders = ", ".join(["?"] * len(fields))
        query = f"{table} ({columns}) VALUES ({placeholders})"
        parameters = ()
        for field in fields:
            try:
                parameters += (data[field],)
            except:
                parameters += ("None",)
                
        print("Info : data- mapped")
        return query, parameters
    
    def _map_from_database(self, results, table_columns):
        '''Converts the database output to a dictionary based on the database keys
        Args:
            result: the result of the database queory
            table_columns: a dictionary of columns found in the database
        Returns:
            mapped_result: a dictionary of results, appropriately mapped to the correct columns
        '''
        mapped_result = {}

        for row_id, result in enumerate(results):
            mapped_result[row_id] = {}

            for column, value in zip(table_columns, result):
                mapped_result[row_id][column] = value

        return mapped_result

    def _map_remove_row(self, table:str, header:str, data:any):
        '''constructs a query to remove a row from the database
        Args:
            table: the table to target as a string
            header: the header to search for as a string
            data: the data to match, this must match the columns datatype'''
        query = f"{table} WHERE ({header}) = (?);"
        parameters = data
        return query, parameters

    def _map_update_sku(self, database_table, data:dict, headers:list):
        '''creates an update queory based on the given keys
            Args:
            database_table: a string containing the name of the database table to update
            sku: a dictionary containing the sku data relevent to the database
            headers: the headers to fit the data into, these must match the keys in the dict
        '''
        columns = " = ? AND ".join(headers)
        columns += " = ?"
        parameters = (data.get("sku"), )
        for field in headers:
            try:
                parameters += (data[field],)
            except:
                parameters += ("None",)
        query = f"UPDATE {database_table} SET sku = ? WHERE {columns};"
        return query, parameters
