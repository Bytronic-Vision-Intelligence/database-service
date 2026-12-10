import re
import sqlite3

from .database_actions import DatabaseActions
import logging

logger = logging.getLogger(__name__)

class SqliteDatabaseActions(DatabaseActions):
    def __init__(self, database_location):
        self.database_name = database_location
        self.connection = self._connect(database_location)

    def _connect(self, database_location):
        '''Overrides the base connect class with sqlite commands for local database functionality'''
        connection = None
        try:
            connection = sqlite3.connect(database_location)
        except Exception as e:
            raise ConnectionError(f"Unable to connect to database: {e}")
        return connection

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
        query = f"SELECT * FROM {table} WHERE ({header}) = (?);"
        parameters = data
        return query, parameters
    
    def _construct_search_query(
            self, 
            terms:dict, 
            database_table:str,
            headers:list,
            result_columns:list = None
        ):
        '''creates a search queory from a dictionary of terms
        Args:
            terms: a dictionary of terms to be used for the search
            result_columns: the columns to return; None returns every column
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
        query = f"SELECT {self._select_list(result_columns)} FROM {database_table} WHERE ({columns}) = ({placeholders});"
        parameters = tuple(terms[field] for field in fields)
        return query, parameters

    def _construct_fuzzy_search_query(
            self, 
            terms:dict, 
            database_table:str, 
            threshold:int,
            headers:list,
            max_results:int = None,
            result_columns:list = None,
            order_columns:list = None
        ):
        '''creates a search queory from a dictionary of terms
        Args:
            terms: a dictionary of terms to be used for the search
            order_columns: the columns that rank the results nearest first; None ranks by every ranged
                column (as always)'''
        
        fields = headers
        if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", database_table):
            raise ValueError("Invalid database table name")
        if not fields:
            raise ValueError("No data fields supplied")
        if any(not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", field) for field in fields):
            raise ValueError("Invalid database column name")

        # {exact: true} columns (e.g. the method a measurement was taken with) must be equal; the
        # others match within their tolerance
        exact = [field for field in fields if self._is_exact(field, threshold)]
        ranged = [field for field in fields if field not in exact]
        conditions = [f"ABS({field} - ?) <= ?" for field in ranged] + [f"{field} = ?" for field in exact]

        tolerances = [max(self._tolerance(field, terms[field], threshold), 1e-9) for field in ranged]
        # nearest first: each column's distance as a share of its tolerance, summed. Object-matching
        # reads only the first match_count results, so row order would drop a close plate stored
        # late (SKU 67 was 11th of 15 in its size group and never reached the matcher).
        # opt-in search_order: rank by some columns only. At Churchill (2026-12-08) the outline-based
        # perimeter of rimmed plates jumps by 4-5 %, which pushed the right part out of the nearest 8
        ranking = [field for field in ranged if order_columns is None or field in order_columns]
        closeness = " + ".join(f"ABS({field} - ?) / ?" for field in ranking) or "rowid"
        select = self._select_list(result_columns)
        query = f"""
            SELECT {select}
            FROM {database_table}
            WHERE {" AND ".join(conditions)}
            ORDER BY {closeness}
        """.strip()

        condition_parameters = tuple(
            value
            for field, tolerance in zip(ranged, tolerances)
            for value in (terms[field], tolerance)
        )
        closeness_parameters = tuple(
            value
            for field, tolerance in zip(ranged, tolerances)
            if field in ranking
            for value in (terms[field], tolerance)
        )
        parameters = condition_parameters + tuple(terms[field] for field in exact) + closeness_parameters
        if max_results:
            # two steps: pick the nearest rows by their measurements alone, which the search index
            # covers, then read only those rows. Reading SELECT * for every row in tolerance reads
            # each plate's reference images (about 2 MB) and costs about 4 ms per stored plate.
            query = f"""
            SELECT {select}
            FROM {database_table}
            WHERE rowid IN (
                SELECT rowid
                FROM {database_table}
                WHERE {" AND ".join(conditions)}
                ORDER BY {closeness}
                LIMIT ?
            )
            ORDER BY {closeness}
            """.strip()
            parameters += (int(max_results),) + closeness_parameters

        return query, parameters

    @staticmethod
    def _select_list(result_columns:list = None) -> str:
        '''the SELECT list for a search: only the columns a result needs, so a search does not
        read images nobody uses (each image is a large BLOB); None selects every column
        Args:
            result_columns: column names, already checked against the table at start-up
        '''
        if not result_columns:
            return "*"
        if any(not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", column) for column in result_columns):
            raise ValueError("Invalid database column name")
        return ", ".join(result_columns)

    def create_search_index(self, database_table:str, columns:list):
        '''indexes the searchable columns, so a search reads the measurements without the reference
        images stored in the same rows
        Args:
            database_table: the table searched
            columns: the searchable columns, in search order
        '''
        if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", database_table):
            raise ValueError("Invalid database table name")
        if not columns or any(not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", c) for c in columns):
            raise ValueError("Invalid database column name")
        name = f"idx_{database_table}_search"
        self.execute_query(f"CREATE INDEX IF NOT EXISTS {name} ON {database_table} ({', '.join(columns)})", ())
        return name

    @staticmethod
    def _tolerance(field:str, value:float, threshold) -> float:
        '''how far a stored value may be from the measured one and still match
        Args:
            field: the column being searched
            value: the measured value
            threshold: a percentage of the value for every column, or per-column tolerances
                {column: {"absolute": 1.5} or {"percent": 2.5}}. "absolute" is in the column's own
                units (mm, pixels, grams...). Columns can need different kinds of tolerance: a depth
                of 25 mm and a perimeter of 700 mm vary by very different amounts, so one percentage
                does not suit both.
        Returns:
            the tolerance in the column's units
        '''
        if isinstance(threshold, dict):
            spec = threshold.get(field)
            if not isinstance(spec, dict) or len(spec) != 1 or not set(spec) <= {"absolute", "percent", "exact"}:
                raise ValueError(f"search_tolerances.{field} must be {{absolute: n}}, {{percent: n}} or {{exact: true}}, not {spec!r}")
            (unit, amount), = spec.items()
            if unit == "exact":
                if amount is not True:
                    raise ValueError(f"search_tolerances.{field}.exact must be true, not {amount!r}")
                return 0.0
            tolerance = float(amount) if unit == "absolute" else abs(float(value)) * float(amount) / 100
        else:
            tolerance = abs(float(value)) * float(threshold) / 100
        if tolerance < 0:
            raise ValueError("Threshold must be non-negative")
        return tolerance

    @staticmethod
    def _is_exact(field:str, threshold) -> bool:
        '''True for a column searched by equality ({exact: true}): text such as the method the
        measurement was taken with, where "near" has no meaning'''
        return isinstance(threshold, dict) and threshold.get(field) == {"exact": True}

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
        logger.debug("Headers: %s", fields)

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
            # a field the capture lacks is stored empty (NULL), not as the text "None", which
            # object-matching would try to decode as an image and the HMI would show as a value
            parameters += (data.get(field),)

        logger.debug("Data- mapped")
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
        # The row is found by its sku; every other column the new capture carries replaces the
        # stored value. Columns missing from it (an image read that timed out) keep theirs.
        if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", database_table):
            raise ValueError("Invalid database table name")
        fields = [field for field in headers if field not in ("id", "sku") and data.get(field) is not None]
        if any(not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", field) for field in fields):
            raise ValueError("Invalid database column name")
        if not fields:
            return None, None
        assignments = ", ".join(f"{field} = ?" for field in fields)
        parameters = tuple(data[field] for field in fields) + (data.get("sku"),)
        query = f"UPDATE {database_table} SET {assignments} WHERE sku = ?;"
        return query, parameters

    # ---- edit_row (DB-31): change named columns of one row, found by its id ----

    @staticmethod
    def _identifier(name: str, what: str) -> str:
        if not isinstance(name, str) or not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", name):
            raise ValueError(f"Invalid database {what} name")
        return name

    def row_exists(self, database_table: str, row_id) -> bool:
        '''True when the table has a row with this id'''
        table = self._identifier(database_table, "table")
        return bool(self.execute_query(f"SELECT 1 FROM {table} WHERE id = ? LIMIT 1;", (row_id,)))

    def value_taken(self, database_table: str, column: str, value, row_id) -> bool:
        '''True when a row other than this one already holds the value in the column'''
        table, column = self._identifier(database_table, "table"), self._identifier(column, "column")
        query = f"SELECT 1 FROM {table} WHERE {column} = ? AND id != ? LIMIT 1;"
        return bool(self.execute_query(query, (value, row_id)))

    def edit_row(self, database_table: str, row_id, fields: dict) -> None:
        '''sets the given columns of the row with this id; no other row or column changes, nothing is inserted
        Raises:
            ValueError for a table or column name that is not a plain identifier, or when no row has the id'''
        table = self._identifier(database_table, "table")
        columns = [self._identifier(column, "column") for column in fields]
        assignments = ", ".join(f"{column} = ?" for column in columns)
        cursor = self.connection.cursor()
        try:
            cursor.execute(f"UPDATE {table} SET {assignments} WHERE id = ?;", (*fields.values(), row_id))
            if cursor.rowcount != 1:
                raise ValueError(f"expected one row with id {row_id}, found {cursor.rowcount}")
            self.connection.commit()
        except Exception:
            # the connection is shared with searches: never leave this change half-open on it
            self.connection.rollback()
            raise
        finally:
            cursor.close()
