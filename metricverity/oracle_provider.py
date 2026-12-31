"""Oracle Thin snapshot adapter. UI registration requires live acceptance."""

from contextlib import closing, contextmanager
import os
import re
import ssl

import certifi

from metricverity.database_ingestion import BATCH_SIZE, Column, Table, budget_value, endpoint
from metricverity.ingestion import FileInputError

TABLES = """
SELECT t.owner, t.table_name
FROM all_tables t JOIN all_users u ON u.username=t.owner
WHERE u.oracle_maintained='N' AND t.temporary='N' AND t.nested='NO'
AND NOT EXISTS (SELECT 1 FROM all_external_tables e
                WHERE e.owner=t.owner AND e.table_name=t.table_name)
AND (t.owner=SYS_CONTEXT('USERENV','SESSION_USER') OR EXISTS (
    SELECT 1 FROM all_tab_privs p
    WHERE p.table_schema=t.owner AND p.table_name=t.table_name
    AND p.privilege IN ('SELECT','READ')
    AND (p.grantee IN ('PUBLIC',SYS_CONTEXT('USERENV','SESSION_USER'))
         OR p.grantee IN (SELECT role FROM session_roles))
))
"""
COLUMNS = """
SELECT c.column_name, c.data_type, c.data_precision, c.data_scale, c.char_length,
       CASE WHEN EXISTS (
           SELECT 1 FROM all_constraints k JOIN all_cons_columns kc
           ON kc.owner=k.owner AND kc.constraint_name=k.constraint_name
           WHERE k.owner=c.owner AND k.table_name=c.table_name
           AND k.constraint_type='P' AND k.status='ENABLED' AND kc.column_name=c.column_name
       ) THEN 1 ELSE 0 END
FROM all_tab_columns c
WHERE c.owner=:owner AND c.table_name=:table_name
ORDER BY c.column_id
"""


def identifier(value):
    return '"' + value.replace('"', '""') + '"'


def expression(name, kind):
    quoted = identifier(name)
    if kind in {"CHAR", "NCHAR", "VARCHAR2", "NVARCHAR2"}:
        return quoted
    if kind in {"NUMBER", "FLOAT"}:
        return f"""TO_CHAR({quoted}, 'TM9', 'NLS_NUMERIC_CHARACTERS=''.,''')"""
    if kind == "DATE":
        return f"""TO_CHAR({quoted}, 'SYYYY-MM-DD"T"HH24:MI:SS')"""
    if re.fullmatch(r"TIMESTAMP\([0-9]\)( WITH (LOCAL )?TIME ZONE)?", kind):
        timezone = "TZH:TZM" if kind.endswith("WITH TIME ZONE") else ""
        if "LOCAL TIME ZONE" not in kind:
            return f"""TO_CHAR({quoted}, 'SYYYY-MM-DD"T"HH24:MI:SS.FF9{timezone}')"""
    raise FileInputError(f"Oracle column {name!r} uses an unsupported type. Choose a supported source table.")


def declared_type(kind, precision, scale, length):
    if kind == "NUMBER" and precision is not None:
        return f"NUMBER({precision},{scale})"
    if kind in {"CHAR", "NCHAR", "VARCHAR2", "NVARCHAR2"}:
        return f"{kind}({length})"
    return kind


class Oracle:
    name = "Oracle Database"

    @contextmanager
    def transaction(self, settings):
        if settings.tls != "verify-full":
            raise FileInputError("Oracle requires verified TCPS.")
        if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,252}", settings.database):
            raise FileInputError("Enter a single Oracle service name.")
        _, address = endpoint(settings)
        # The network destination is pinned. Use the operator-specified full server DN
        # for identity verification independent of DNS, along with the trusted CA.
        server_dn = os.environ.get("METRICVERITY_ORACLE_SERVER_CERT_DN")
        if not server_dn or any(token in server_dn for token in ("(", ")", "\n", "\r", "\x00")):
            raise FileInputError("Configure the expected Oracle TCPS certificate DN on the application host.")
        try:
            import oracledb
        except ImportError:
            raise FileInputError("Install python-oracledb to validate the Oracle adapter.") from None
        if not oracledb.is_thin_mode():
            raise FileInputError("Oracle requires python-oracledb Thin mode.")
        try:
            context = ssl.create_default_context(
                cafile=os.environ.get("METRICVERITY_DB_CA_FILE") or certifi.where()
            )
            with closing(oracledb.connect(
                user=settings.username, password=settings.password, host=address, port=settings.port,
                service_name=settings.database, protocol="tcps", ssl_context=context,
                ssl_server_dn_match=True, ssl_server_cert_dn=server_dn, retry_count=0,
                tcp_connect_timeout=budget_value("CONNECT_SECONDS", 5, 120),
            )) as connection:
                connection.call_timeout = budget_value("STATEMENT_SECONDS", 60, 1800) * 1000
                with closing(connection.cursor()) as cursor:
                    cursor.execute("SET TRANSACTION READ ONLY")
                yield connection
        except (oracledb.Error, OSError):
            raise FileInputError(
                "Oracle connection or read failed. Check the service, credentials, permissions, TCPS and timeout."
            ) from None

    def test(self, settings):
        with self.transaction(settings) as connection, closing(connection.cursor()) as cursor:
            cursor.execute("SELECT 1 FROM dual").fetchone()

    def schemas(self, settings):
        with self.transaction(settings) as connection, closing(connection.cursor()) as cursor:
            cursor.execute("SELECT DISTINCT item.owner FROM (" + TABLES + ") item ORDER BY item.owner")
            return tuple(row[0] for row in cursor)

    def tables(self, settings, schema):
        with self.transaction(settings) as connection, closing(connection.cursor()) as cursor:
            cursor.execute(TABLES + " AND t.owner=:owner ORDER BY t.table_name", owner=schema)
            return tuple(Table(*row) for row in cursor)

    def _fields(self, connection, table):
        binds = {"owner": table.schema, "table_name": table.name}
        with closing(connection.cursor()) as cursor:
            cursor.execute(TABLES + " AND t.owner=:owner AND t.table_name=:table_name", binds)
            if cursor.fetchone() is None:
                raise FileInputError("Choose a readable Oracle table.")
            cursor.execute(COLUMNS, binds)
            fields = cursor.fetchmany(1001)
        if not 1 <= len(fields) <= 1000:
            raise FileInputError("Choose an Oracle table with between 1 and 1,000 readable columns.")
        return fields

    def describe(self, settings, table):
        with self.transaction(settings) as connection:
            return self._columns(self._fields(connection, table))

    @staticmethod
    def _columns(fields):
        return tuple(Column(name, declared_type(kind, precision, scale, length), bool(key))
                     for name, kind, precision, scale, length, key in fields)

    @contextmanager
    def rows(self, settings, table):
        with self.transaction(settings) as connection, closing(connection.cursor()) as cursor:
            fields = self._fields(connection, table)
            columns = self._columns(fields)
            values = ", ".join(expression(name, kind) for name, kind, *_ in fields)
            order = ", ".join(identifier(column.name) for column in columns if column.primary)
            source = f"{identifier(table.schema)}.{identifier(table.name)}"
            cursor.arraysize = BATCH_SIZE
            cursor.prefetchrows = 0
            cursor.execute(f"SELECT {values} FROM {source} ORDER BY {order or 'ROWID'}")

            def records():
                while batch := cursor.fetchmany(BATCH_SIZE):
                    yield from batch

            yield columns, records()
