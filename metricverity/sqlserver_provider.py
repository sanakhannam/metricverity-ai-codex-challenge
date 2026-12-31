"""SQL Server adapter awaiting live validation before UI registration."""

from contextlib import closing, contextmanager

from metricverity.database_ingestion import BATCH_SIZE, Column, Table, budget_value, endpoint
from metricverity.ingestion import FileInputError

DRIVER = "ODBC Driver 18 for SQL Server"
TABLES = """
SELECT s.name,t.name
FROM sys.tables t JOIN sys.schemas s ON s.schema_id=t.schema_id
WHERE t.is_ms_shipped=0
AND HAS_PERMS_BY_NAME(QUOTENAME(s.name)+'.'+QUOTENAME(t.name),'OBJECT','SELECT')=1
"""
COLUMNS = """
SELECT c.name, ty.name, c.max_length, c.precision, c.scale,
       CASE WHEN EXISTS (
          SELECT 1 FROM sys.indexes i JOIN sys.index_columns ic
          ON ic.object_id=i.object_id AND ic.index_id=i.index_id
          WHERE i.object_id=c.object_id AND i.is_primary_key=1
          AND ic.column_id=c.column_id AND ic.key_ordinal>0
       ) THEN 1 ELSE 0 END
FROM sys.columns c JOIN sys.types ty ON ty.user_type_id=c.user_type_id
WHERE c.object_id=OBJECT_ID(?, 'U') AND c.is_hidden=0
ORDER BY c.column_id
"""


def identifier(value):
    return "[" + value.replace("]", "]]") + "]"


def attribute(value):
    return "{" + str(value).replace("}", "}}") + "}"


def qualified(table):
    return f"{identifier(table.schema)}.{identifier(table.name)}"


def declared_type(kind, size, precision, scale):
    if kind in {"decimal", "numeric"}:
        return f"{kind}({precision},{scale})"
    if kind in {"nvarchar", "nchar", "varchar", "char", "varbinary", "binary"}:
        width = "max" if size == -1 else size // 2 if kind.startswith("n") else size
        return f"{kind}({width})"
    if kind in {"datetime2", "datetimeoffset", "time"}:
        return f"{kind}({scale})"
    return kind


class SQLServer:
    name = "Microsoft SQL Server"

    @contextmanager
    def transaction(self, settings):
        if settings.tls != "verify-full":
            raise FileInputError("SQL Server requires verified TLS.")
        host, address = endpoint(settings)
        if ":" in address:
            address = f"[{address}]"
        try:
            import pyodbc
        except ImportError:
            raise FileInputError("Install pyodbc and Microsoft ODBC Driver 18 to validate SQL Server.") from None
        if DRIVER not in pyodbc.drivers():
            raise FileInputError("Microsoft ODBC Driver 18 for SQL Server is unavailable.")
        options = {
            "Driver": DRIVER, "Server": f"tcp:{address},{settings.port}", "HostnameInCertificate": host,
            "Database": settings.database, "UID": settings.username, "PWD": settings.password,
            "Encrypt": "yes", "TrustServerCertificate": "no", "ApplicationIntent": "ReadOnly",
        }
        try:
            with closing(pyodbc.connect(
                ";".join(f"{key}={attribute(value)}" for key, value in options.items()),
                timeout=budget_value("CONNECT_SECONDS", 5, 120), autocommit=False,
            )) as connection:
                connection.timeout = budget_value("STATEMENT_SECONDS", 60, 1800)
                with closing(connection.cursor()) as cursor:
                    cursor.execute("SELECT IS_SRVROLEMEMBER('sysadmin'), IS_ROLEMEMBER('db_owner'), "
                                   "IS_ROLEMEMBER('db_datawriter')")
                    if tuple(cursor.fetchone()) != (0, 0, 0):
                        raise FileInputError("Use a least-privilege SQL Server login with SELECT grants only.")
                    cursor.execute("SET TRANSACTION ISOLATION LEVEL SERIALIZABLE")
                yield connection
        except pyodbc.Error:
            raise FileInputError("SQL Server connection or read failed. Check credentials, permissions and TLS.") from None

    def test(self, settings):
        with self.transaction(settings) as connection, closing(connection.cursor()) as cursor:
            cursor.execute("SELECT 1").fetchone()

    def schemas(self, settings):
        with self.transaction(settings) as connection, closing(connection.cursor()) as cursor:
            return tuple(dict.fromkeys(row[0] for row in cursor.execute(TABLES + " ORDER BY s.name,t.name")))

    def tables(self, settings, schema):
        with self.transaction(settings) as connection, closing(connection.cursor()) as cursor:
            return tuple(Table(*row) for row in cursor.execute(TABLES + " AND s.name=? ORDER BY t.name", schema))

    def _fields(self, connection, table):
        name = qualified(table)
        with closing(connection.cursor()) as cursor:
            if cursor.execute(TABLES + " AND s.name=? AND t.name=?", table.schema, table.name).fetchone() is None:
                raise FileInputError("Choose a readable SQL Server table.")
            for permission in ("INSERT", "UPDATE", "DELETE", "ALTER", "CONTROL"):
                if tuple(cursor.execute("SELECT HAS_PERMS_BY_NAME(?, 'OBJECT', ?)", name, permission).fetchone()) != (0,):
                    raise FileInputError("The selected SQL Server table requires SELECT-only access.")
            fields = tuple(cursor.execute(COLUMNS, name))
        if not 1 <= len(fields) <= 1000:
            raise FileInputError("Choose a SQL Server table with between 1 and 1,000 readable columns.")
        return fields

    def describe(self, settings, table):
        with self.transaction(settings) as connection:
            return tuple(Column(name, declared_type(kind, width, precision, scale), bool(key))
                         for name, kind, width, precision, scale, key in self._fields(connection, table))

    @contextmanager
    def rows(self, settings, table):
        with self.transaction(settings) as connection, closing(connection.cursor()) as cursor:
            fields = self._fields(connection, table)
            columns = tuple(Column(name, declared_type(kind, width, precision, scale), bool(key))
                            for name, kind, width, precision, scale, key in fields)
            expressions = []
            for column, kind, *_ in fields:
                style = (2 if kind in {"binary", "varbinary", "image", "timestamp", "rowversion"} else
                         126 if kind in {"date", "time", "datetime", "datetime2", "datetimeoffset", "smalldatetime"} else
                         3 if kind in {"real", "float"} else 2 if kind in {"money", "smallmoney"} else None)
                suffix = f", {style}" if style is not None else ""
                expressions.append(f"CONVERT(nvarchar(max), {identifier(column)}{suffix})")
            primary = ", ".join(identifier(col.name) for col in columns if col.primary)
            order = f" ORDER BY {primary}" if primary else ""
            cursor.execute(f"SELECT {', '.join(expressions)} FROM {qualified(table)}{order}")

            def batches():
                while batch := cursor.fetchmany(BATCH_SIZE):
                    for row in batch:
                        yield tuple(row)

            yield columns, batches()
