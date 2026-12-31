"""Read a private uploaded SQLite copy through the shared snapshot interface."""

from contextlib import closing, contextmanager
from dataclasses import dataclass
from pathlib import Path
import sqlite3
from time import monotonic

from metricverity.database_ingestion import BATCH_SIZE, Column, Table, budget_value
from metricverity.ingestion import FileInputError

SQLITE_EXTENSIONS = (".db", ".sqlite", ".sqlite3")


@dataclass(frozen=True)
class SQLiteSettings:
    path: Path


def identifier(value):
    return '"' + value.replace('"', '""') + '"'


class SQLite:
    name = "SQLite"

    @contextmanager
    def transaction(self, settings):
        try:
            with settings.path.open("rb") as source:
                header = source.read(100)
            if len(header) != 100 or not header.startswith(b"SQLite format 3\0"):
                raise FileInputError("Choose a valid, self-contained SQLite database file.")
            if header[18:20] != b"\x01\x01":
                raise FileInputError("Upload a standalone SQLite backup in rollback-journal mode. WAL-mode files may depend on a separate WAL file.")
            end = monotonic() + budget_value("IMPORT_SECONDS", 1800, 86400)
            with closing(sqlite3.connect(settings.path.as_uri() + "?mode=ro&immutable=1", uri=True)) as db:
                db.execute("PRAGMA trusted_schema=OFF")
                db.execute("PRAGMA query_only=ON")
                db.setlimit(sqlite3.SQLITE_LIMIT_LENGTH, budget_value("ROW_BYTES", 8 * 1024**2, 256 * 1024**2))
                db.set_progress_handler(lambda: int(monotonic() > end), 10000)
                names = {row[0] for row in db.execute("SELECT name FROM main.sqlite_schema WHERE type='table'")}
                if {"records", "distinct_cells"}.issubset(names):
                    columns = {row[1] for row in db.execute("PRAGMA main.table_info(records)")}
                    if {"source_id", "payload", "first_id", "excluded"}.issubset(columns):
                        raise FileInputError("Internal MetricVerity staging databases are not supported as source files.")
                yield db
        except (OSError, sqlite3.Error, UnicodeError):
            raise FileInputError("SQLite could not read this database within the available resource budget. Check the file or export a fresh backup.") from None

    def test(self, settings):
        with self.transaction(settings) as db:
            self._tables(db)

    def schemas(self, settings):
        with self.transaction(settings) as db:
            return ("main",) if self._tables(db) else ()

    def _tables(self, db):
        return tuple(Table("main", name) for (name,) in db.execute("""
            SELECT name FROM pragma_table_list
            WHERE schema='main' AND type='table' AND substr(name,1,7)<>'sqlite_'
            ORDER BY name
        """))

    def tables(self, settings, schema):
        if schema != "main":
            return ()
        with self.transaction(settings) as db:
            return self._tables(db)

    def _fields(self, db, table):
        if table not in self._tables(db):
            raise FileInputError("Choose a supported SQLite user table.")
        fields = tuple(db.execute("""
            SELECT name,type,pk FROM pragma_table_xinfo(?, 'main')
            WHERE hidden=0 ORDER BY cid
        """, (table.name,)))
        if not 1 <= len(fields) <= 1000:
            raise FileInputError("Choose a SQLite table with between 1 and 1,000 stored columns.")
        return fields

    def describe(self, settings, table):
        with self.transaction(settings) as db:
            return tuple(Column(name, kind, bool(pk)) for name, kind, pk in self._fields(db, table))

    @contextmanager
    def rows(self, settings, table):
        with self.transaction(settings) as db:
            fields = self._fields(db, table)
            columns = tuple(Column(name, kind, bool(pk)) for name, kind, pk in fields)
            projection = ", ".join(identifier(col.name) for col in columns)
            keys = ", ".join(identifier(name) for name, _, pk in sorted(fields, key=lambda item: item[2]) if pk)
            order = f" ORDER BY {keys}" if keys else ""
            with closing(db.execute(f"SELECT {projection} FROM main.{identifier(table.name)}{order}")) as cursor:
                def batches():
                    while batch := cursor.fetchmany(BATCH_SIZE):
                        for row in batch:
                            yield tuple(None if value is None else
                                        "0x" + value.hex() if isinstance(value, bytes) else str(value)
                                        for value in row)

                yield columns, batches()
