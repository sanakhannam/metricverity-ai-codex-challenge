"""Read-only Snowflake adapter, pending live verification and UI registration."""

from contextlib import closing, contextmanager
from dataclasses import dataclass, field
import os
import re

from metricverity.database_ingestion import BATCH_SIZE, Column, Table, budget_value
from metricverity.ingestion import FileInputError


@dataclass(frozen=True)
class SnowflakeSettings:
    account: str
    warehouse: str
    database: str
    schema: str
    role: str
    username: str
    access_token: str = field(repr=False)


def identifier(name):
    return '"' + name.replace('"', '""') + '"'


class Snowflake:
    name = "Snowflake"

    @contextmanager
    def connection(self, settings):
        allowed = {item.strip().casefold() for item in
                   os.environ.get("METRICVERITY_SNOWFLAKE_ACCOUNTS", "").split(",")}
        if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]{0,127}", settings.account):
            raise FileInputError("Enter a single Snowflake account identifier.")
        if settings.account.casefold() not in allowed:
            raise FileInputError("Configure the authorized Snowflake account on the application host.")
        if not all((settings.username, settings.warehouse, settings.database, settings.role,
                    settings.access_token)):
            raise FileInputError("Enter an OAuth token, user, warehouse, database and read-only role.")
        try:
            import snowflake.connector as driver
        except ImportError:
            raise FileInputError("Install the official Snowflake Python connector.") from None
        timeout = budget_value("STATEMENT_SECONDS", 60, 1800)
        try:
            with closing(driver.connect(
                account=settings.account, user=settings.username, token=settings.access_token,
                authenticator="oauth", warehouse=settings.warehouse, database=settings.database,
                role=settings.role, login_timeout=budget_value("CONNECT_SECONDS", 5, 120),
                network_timeout=timeout, socket_timeout=timeout, ocsp_fail_open=False, insecure_mode=False,
                client_prefetch_threads=1, client_session_keep_alive=False,
                session_parameters={"STATEMENT_TIMEOUT_IN_SECONDS": timeout, "TIMEZONE": "UTC",
                                    "QUERY_RESULT_FORMAT": "JSON"},
            )) as connection:
                yield connection
        except driver.Error:
            raise FileInputError(
                "Snowflake authentication or read failed. Check the account, OAuth token, grants and timeout."
            ) from None

    def test(self, settings):
        with self.connection(settings) as connection, closing(connection.cursor()) as cursor:
            cursor.execute("SELECT 1").fetchone()

    def schemas(self, settings):
        with self.connection(settings) as connection, closing(connection.cursor()) as cursor:
            cursor.execute(
                "SELECT DISTINCT TABLE_SCHEMA FROM "
                f"{identifier(settings.database)}.INFORMATION_SCHEMA.TABLES "
                "WHERE TABLE_TYPE='BASE TABLE' ORDER BY TABLE_SCHEMA"
            )
            return tuple(row[0] for row in cursor if not settings.schema or row[0] == settings.schema)

    def tables(self, settings, schema):
        if settings.schema and settings.schema != schema:
            raise FileInputError("Choose the configured Snowflake schema.")
        with self.connection(settings) as connection, closing(connection.cursor()) as cursor:
            cursor.execute(
                f"SELECT TABLE_NAME FROM {identifier(settings.database)}.INFORMATION_SCHEMA.TABLES "
                "WHERE TABLE_SCHEMA=%s AND TABLE_TYPE='BASE TABLE' ORDER BY TABLE_NAME", (schema,)
            )
            return tuple(Table(schema, row[0]) for row in cursor)

    @staticmethod
    def _source(settings, table):
        if settings.schema and settings.schema != table.schema:
            raise FileInputError("Choose the configured Snowflake schema.")
        return ".".join(map(identifier, (settings.database, table.schema, table.name)))

    def _columns(self, cursor, settings, table):
        source = self._source(settings, table)
        cursor.execute(
            f"SELECT 1 FROM {identifier(settings.database)}.INFORMATION_SCHEMA.TABLES "
            "WHERE TABLE_SCHEMA=%s AND TABLE_NAME=%s AND TABLE_TYPE='BASE TABLE'",
            (table.schema, table.name),
        )
        if cursor.fetchone() is None:
            raise FileInputError("Choose an available Snowflake base table.")
        cursor.execute("SHOW PRIMARY KEYS IN TABLE " + source)
        name_index = [item[0].casefold() for item in cursor.description].index("column_name")
        primary = {row[name_index] for row in cursor}
        cursor.execute("DESCRIBE TABLE " + source)
        return tuple(Column(row[0], row[1], row[0] in primary) for row in cursor if row[2] == "COLUMN")

    def describe(self, settings, table):
        with self.connection(settings) as connection, closing(connection.cursor()) as cursor:
            return self._columns(cursor, settings, table)

    @contextmanager
    def rows(self, settings, table):
        with self.connection(settings) as connection, closing(connection.cursor()) as cursor:
            columns = self._columns(cursor, settings, table)
            if not 1 <= len(columns) <= 1000:
                raise FileInputError("Choose a Snowflake table with between 1 and 1,000 columns.")
            values = ", ".join(text_expression(column) for column in columns)
            order = ", ".join(identifier(column.name) for column in columns if column.primary)
            suffix = f" ORDER BY {order}" if order else ""
            cursor.execute(f"SELECT {values} FROM {self._source(settings, table)}{suffix}")

            def records():
                while batch := cursor.fetchmany(BATCH_SIZE):
                    yield from batch

            yield columns, records()


def text_expression(column):
    kind = column.data_type.split("(", 1)[0].upper()
    name = identifier(column.name)
    temporal = {
        "DATE": "YYYY-MM-DD", "TIME": "HH24:MI:SS.FF9",
        "TIMESTAMP_NTZ": "YYYY-MM-DD HH24:MI:SS.FF9",
        "TIMESTAMP_LTZ": "YYYY-MM-DD HH24:MI:SS.FF9 TZH:TZM",
        "TIMESTAMP_TZ": "YYYY-MM-DD HH24:MI:SS.FF9 TZH:TZM",
    }
    if kind in temporal:
        return f"TO_VARCHAR({name}, '{temporal[kind]}')"
    if kind in {"VARCHAR", "CHAR", "TEXT", "NUMBER", "FLOAT", "BOOLEAN"}:
        return f"TO_VARCHAR({name})"
    raise FileInputError(f"Snowflake column {column.name!r} uses an unsupported type.")
