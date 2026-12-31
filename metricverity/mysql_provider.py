"""Read-only MySQL provider for the shared database snapshot pipeline."""

from contextlib import closing, contextmanager
import os
import socket
import ssl

import certifi
from pymysql.connections import Connection
from pymysql.constants import CLIENT
from pymysql.cursors import SSCursor
from pymysql.err import MySQLError

from metricverity.database_ingestion import Column, Table, budget_value, endpoint
from metricverity.ingestion import FileInputError


class VerifiedConnection(Connection):
    def _request_authentication(self):
        # PyMySQL otherwise permits a server without TLS capability to continue.
        if self.ssl and not self.server_capabilities & CLIENT.SSL:
            raise FileInputError("The MySQL server does not offer TLS. Use a verified TLS endpoint.")
        super()._request_authentication()


TABLES = """
SELECT t.TABLE_SCHEMA,t.TABLE_NAME
FROM information_schema.TABLES t
WHERE t.TABLE_TYPE='BASE TABLE' AND t.ENGINE='InnoDB'
AND t.TABLE_SCHEMA NOT IN ('information_schema','mysql','performance_schema','sys')
AND EXISTS (SELECT 1 FROM information_schema.COLUMNS c
            WHERE c.TABLE_SCHEMA=t.TABLE_SCHEMA AND c.TABLE_NAME=t.TABLE_NAME)
AND NOT EXISTS (SELECT 1 FROM information_schema.COLUMNS c
                WHERE c.TABLE_SCHEMA=t.TABLE_SCHEMA AND c.TABLE_NAME=t.TABLE_NAME
                AND FIND_IN_SET('select',c.PRIVILEGES)=0)
"""
COLUMNS = """
SELECT COLUMN_NAME,COLUMN_TYPE,COLUMN_KEY,DATA_TYPE
FROM information_schema.COLUMNS
WHERE TABLE_SCHEMA=%s AND TABLE_NAME=%s
ORDER BY ORDINAL_POSITION
"""


def identifier(name):
    return "`" + name.replace("`", "``") + "`"


def text_expression(name, kind):
    quoted = identifier(name)
    if kind in {"binary", "varbinary", "tinyblob", "blob", "mediumblob", "longblob", "bit",
                "geometry", "point", "linestring", "polygon", "multipoint", "multilinestring",
                "multipolygon", "geometrycollection"}:
        return f"CONCAT('0x',HEX({quoted}))"
    return f"CAST({quoted} AS CHAR CHARACTER SET utf8mb4)"


class MySQL:
    name = "MySQL"

    @contextmanager
    def transaction(self, settings):
        host, address = endpoint(settings)
        connect_seconds = budget_value("CONNECT_SECONDS", 5, 120)
        query_seconds = budget_value("STATEMENT_SECONDS", 60, 1800)
        connection = None
        try:
            tls = None
            if settings.tls == "verify-full":
                tls = ssl.create_default_context(cafile=os.environ.get("METRICVERITY_DB_CA_FILE") or certifi.where())
                tls.minimum_version = ssl.TLSVersion.TLSv1_2
            connection = VerifiedConnection(
                host=host, port=settings.port, database=settings.database, user=settings.username,
                password=settings.password, charset="utf8mb4", connect_timeout=connect_seconds,
                read_timeout=query_seconds, write_timeout=query_seconds, ssl=tls, ssl_disabled=tls is None,
                autocommit=False, local_infile=False, defer_connect=True,
            )
            with closing(socket.create_connection((address, settings.port), connect_seconds)) as transport:
                connection.connect(sock=transport)
                with connection.cursor() as cursor:
                    if tls:
                        cursor.execute("SHOW SESSION STATUS LIKE 'Ssl_cipher'")
                        if not cursor.fetchone()[1]:
                            raise FileInputError("The MySQL connection did not negotiate TLS.")
                    cursor.execute("SET SESSION time_zone = '+00:00'")
                    cursor.execute("SET SESSION MAX_EXECUTION_TIME = %s", (query_seconds * 1000,))
                    cursor.execute("SET SESSION TRANSACTION ISOLATION LEVEL REPEATABLE READ")
                    cursor.execute("SET SESSION TRANSACTION READ ONLY")
                    cursor.execute("START TRANSACTION WITH CONSISTENT SNAPSHOT, READ ONLY")
                    cursor.execute("SELECT @@session.transaction_read_only")
                    if cursor.fetchone() != (1,):
                        raise FileInputError("MySQL did not confirm read-only transaction mode.")
                try:
                    yield connection
                finally:
                    connection.close()
        except (MySQLError, OSError, RuntimeError):
            raise FileInputError(
                "MySQL connection or read failed. Check the hostname, port, credentials, TLS certificate and timeouts."
            ) from None
        finally:
            if connection is not None and connection.open:
                connection.close()

    def test(self, settings):
        with self.transaction(settings) as connection, connection.cursor() as cursor:
            cursor.execute("SELECT 1")
            cursor.fetchone()

    def schemas(self, settings):
        with self.transaction(settings) as connection, connection.cursor() as cursor:
            cursor.execute("SELECT DISTINCT permitted.TABLE_SCHEMA FROM (" + TABLES +
                           ") permitted ORDER BY permitted.TABLE_SCHEMA")
            return tuple(row[0] for row in cursor)

    def tables(self, settings, schema):
        with self.transaction(settings) as connection, connection.cursor() as cursor:
            cursor.execute(TABLES + " AND t.TABLE_SCHEMA=%s ORDER BY t.TABLE_NAME", (schema,))
            return tuple(Table(*row) for row in cursor)

    def _describe(self, connection, table):
        with connection.cursor() as cursor:
            cursor.execute(TABLES + " AND t.TABLE_SCHEMA=%s AND t.TABLE_NAME=%s", (table.schema, table.name))
            if cursor.fetchone() is None:
                raise FileInputError("Choose a readable MySQL InnoDB table.")
            cursor.execute(COLUMNS, (table.schema, table.name))
            fields = cursor.fetchall()
        if not 1 <= len(fields) <= 1000:
            raise FileInputError("Choose a readable MySQL table with between 1 and 1,000 columns.")
        return fields

    def describe(self, settings, table):
        with self.transaction(settings) as connection:
            return tuple(Column(name, declared, key == "PRI")
                         for name, declared, key, _ in self._describe(connection, table))

    @contextmanager
    def rows(self, settings, table):
        with self.transaction(settings) as connection:
            fields = self._describe(connection, table)
            columns = tuple(Column(name, declared, key == "PRI") for name, declared, key, _ in fields)
            values = ", ".join(text_expression(name, kind) for name, _, _, kind in fields)
            primary = ", ".join(identifier(col.name) for col in columns if col.primary)
            order = f" ORDER BY {primary}" if primary else ""
            cursor = connection.cursor(SSCursor)
            try:
                cursor.execute(f"SELECT {values} FROM {identifier(table.schema)}.{identifier(table.name)}{order}")
                yield columns, cursor
            finally:
                # Closing an unfinished SSCursor drains the remote result. The
                # enclosing lease closes the socket instead on cancel/failure.
                if cursor._result is not None:
                    cursor._result.unbuffered_active = False
                cursor.close()
