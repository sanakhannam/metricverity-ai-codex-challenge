"""Read-only PostgreSQL provider. All remote queries are fixed or identifier-quoted."""

from contextlib import contextmanager
import os

import certifi
import psycopg
from psycopg import sql

from metricverity.database_ingestion import BATCH_SIZE, Column, Table, budget_value, endpoint
from metricverity.ingestion import FileInputError


TABLES = """
SELECT n.nspname, c.relname
FROM pg_catalog.pg_class c JOIN pg_catalog.pg_namespace n ON n.oid=c.relnamespace
WHERE c.relkind IN ('r', 'p')
AND pg_catalog.left(n.nspname, 3) <> 'pg_' AND n.nspname <> 'information_schema'
AND pg_catalog.has_schema_privilege(n.oid, 'USAGE')
AND pg_catalog.has_table_privilege(c.oid, 'SELECT')
"""
COLUMNS = """
SELECT a.attname, pg_catalog.format_type(a.atttypid,a.atttypmod),
       EXISTS (SELECT 1 FROM pg_catalog.pg_constraint k
               WHERE k.conrelid=c.oid AND k.contype='p' AND a.attnum=ANY(k.conkey))
FROM pg_catalog.pg_class c JOIN pg_catalog.pg_namespace n ON n.oid=c.relnamespace
JOIN pg_catalog.pg_attribute a ON a.attrelid=c.oid
WHERE n.nspname=%s AND c.relname=%s AND a.attnum>0 AND NOT a.attisdropped
AND c.relkind IN ('r', 'p')
AND pg_catalog.has_schema_privilege(n.oid, 'USAGE')
AND pg_catalog.has_table_privilege(c.oid, 'SELECT')
ORDER BY a.attnum
"""


class PostgreSQL:
    name = "PostgreSQL"
    @contextmanager
    def transaction(self, settings):
        host, address = endpoint(settings)
        connect_timeout = budget_value("CONNECT_SECONDS", 5, 120)
        statement_ms = budget_value("STATEMENT_SECONDS", 60, 1800) * 1000
        ca = os.environ.get("METRICVERITY_DB_CA_FILE") or certifi.where()
        try:
            options = {"sslrootcert": ca} if settings.tls == "verify-full" else {}
            with psycopg.connect(
                host=host, hostaddr=address, port=settings.port, dbname=settings.database,
                user=settings.username, password=settings.password, passfile=os.devnull,
                sslmode=settings.tls, gssencmode="disable", connect_timeout=connect_timeout,
                options=(f"-csearch_path=pg_catalog -cdefault_transaction_read_only=on "
                         f"-cstatement_timeout={statement_ms} -clock_timeout=5000 "
                         f"-cidle_in_transaction_session_timeout={max(statement_ms, 30000)} "
                         "-cTimeZone=UTC -cDateStyle=ISO,YMD -cbytea_output=hex"),
                application_name="MetricVerity read-only import", **options,
            ) as connection:
                connection.read_only = True
                connection.isolation_level = psycopg.IsolationLevel.REPEATABLE_READ
                with connection.transaction():
                    if connection.execute("SHOW transaction_read_only").fetchone() != ("on",):
                        raise FileInputError("PostgreSQL did not confirm a read-only transaction.")
                    yield connection
        except psycopg.OperationalError as error:
            raise FileInputError("PostgreSQL connectivity failed. Check the host, port, credentials, TLS certificate and timeout.") from None
        except psycopg.Error as error:
            if error.sqlstate == "42501":
                raise FileInputError("The PostgreSQL user lacks permission to read the selected source.") from None
            if error.sqlstate == "57014":
                raise FileInputError("The PostgreSQL query exceeded its timeout. Check the table or adjust the statement budget.") from None
            raise FileInputError("PostgreSQL could not read the selected source. Refresh the table list and retry.") from None

    def test(self, settings):
        with self.transaction(settings) as connection:
            connection.execute("SELECT 1").fetchone()

    def schemas(self, settings):
        with self.transaction(settings) as connection:
            return tuple(row[0] for row in connection.execute(
                "SELECT DISTINCT item.nspname FROM (" + TABLES + ") item ORDER BY item.nspname", ()
            ))

    def tables(self, settings, schema):
        with self.transaction(settings) as connection:
            return tuple(Table(*row) for row in connection.execute(
                TABLES + " AND n.nspname=%s ORDER BY c.relname", (schema,)
            ))

    def columns(self, connection, table):
        columns = tuple(Column(*row) for row in connection.execute(COLUMNS, (table.schema, table.name)))
        if not 1 <= len(columns) <= 1000:
            raise FileInputError("Choose a readable PostgreSQL table with between 1 and 1,000 columns.")
        return columns

    def describe(self, settings, table):
        with self.transaction(settings) as connection:
            return self.columns(connection, table)

    @contextmanager
    def rows(self, settings, table):
        with self.transaction(settings) as connection:
            columns = self.columns(connection, table)
            values = sql.SQL(", ").join(sql.SQL("CAST({} AS pg_catalog.text)").format(sql.Identifier(col.name))
                                        for col in columns)
            primary = [sql.Identifier(col.name) for col in columns if col.primary]
            ordering = sql.SQL(", ").join(primary) if primary else sql.SQL("source.tableoid, source.ctid")
            query = sql.SQL("SELECT {} FROM {} AS source ORDER BY {}").format(
                values, sql.Identifier(table.schema, table.name), ordering
            )
            with connection.cursor(name="metricverity_stream") as cursor:
                cursor.itersize = BATCH_SIZE
                cursor.execute(query)
                yield columns, cursor
