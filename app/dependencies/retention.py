"""Deletes rows older than a number of days from one table, a batch at a time.

Configured per table (service.database.tables[0]):
    retention_days: 90           # unset = keep everything (the default)
    retention_column: date_time  # the row's time, text "YYYY-MM-DD HH:MM:SS[.ffffff]" (default date_time)
    retention_check_hours: 6     # how often to look for old rows (default 6)

The service calls tick() from its idle loop. When a check is due, each tick deletes at most one
batch, so writes keep going between batches and the database is never held for long. The check
is over when a batch comes back short; the next one is retention_check_hours later. The first
check runs at start-up. Deleted space is reused by new rows (no VACUUM, the file does not shrink).
"""
import time
from datetime import datetime, timedelta

DATE_FORMAT = "%Y-%m-%d %H:%M:%S"
BATCH_ROWS = 5000


class Retention:
    def __init__(self, database, table: str, days: float, column: str = "date_time",
                 check_hours: float = 6, batch: int = BATCH_ROWS, clock=time.time, now=datetime.now):
        if days is None or float(days) <= 0:
            raise ValueError(f"retention_days must be above 0, got {days!r}")
        self.database = database
        self.table = table
        self.days = float(days)
        self.column = column or "date_time"
        self.check_s = float(check_hours) * 3600.0
        self.batch = int(batch)
        self.clock = clock
        self.now = now
        self.next_check = clock()        # first check at start-up
        self.removed_this_check = 0

    @classmethod
    def from_table_config(cls, database, table_config: dict):
        """A Retention for this table's config, or None when retention_days is not set."""
        days = table_config.get("retention_days")
        if days in (None, "", 0):
            return None
        retention = cls(database, table_config["database_table"], days,
                        column=table_config.get("retention_column") or "date_time",
                        check_hours=table_config.get("retention_check_hours") or 6)
        return retention

    def cutoff(self) -> str:
        cutoff = (self.now() - timedelta(days=self.days)).strftime(DATE_FORMAT)
        return cutoff

    def tick(self) -> int:
        """Deletes one batch when a check is due. Returns the rows deleted."""
        if self.clock() < self.next_check:
            return 0
        cutoff = self.cutoff()
        try:
            removed = self.database.delete_older_than(self.table, self.column, cutoff, self.batch)
        except Exception as err:          # a locked file, ...: try again at the next check
            print(f"Warning : retention on {self.table} failed: {err}", flush=True)
            self.next_check = self.clock() + self.check_s
            return 0
        self.removed_this_check += removed
        if removed < self.batch:          # nothing older left
            if self.removed_this_check:
                print(f"Info : retention removed {self.removed_this_check} rows from {self.table} "
                      f"with {self.column} before {cutoff} ({self.days:g} days)", flush=True)
            self.removed_this_check = 0
            self.next_check = self.clock() + self.check_s
        return removed
