"""SQL Server connection and explicit dialect choices for BOTKIO."""
from contextlib import contextmanager, closing
from pathlib import Path


class SqlServerResult:
    def __init__(self, rows, rowcount):
        self.rows = iter(rows)
        self.rowcount = rowcount

    def __iter__(self):
        return self.rows

    def fetchone(self):
        return next(self.rows, None)


class SqlServerConnection:
    def __init__(self, connection):
        self.connection = connection

    def execute(self, statement, params=()):
        with closing(self.connection.cursor()) as cursor:
            cursor.execute(statement, params)
            rowcount = cursor.rowcount
            columns = [column[0] for column in cursor.description] if cursor.description else []
            rows = [dict(zip(columns, row)) for row in cursor] if columns else []
            while cursor.nextset():
                pass
            return SqlServerResult(rows, rowcount)

    def commit(self):
        self.connection.commit()


def connect(connection_string):
    try:
        import pyodbc
    except ImportError as error:
        raise RuntimeError("Установите pyodbc для подключения к SQL Server.") from error
    raw = pyodbc.connect(connection_string, timeout=10, autocommit=False)
    try:
        with closing(raw.cursor()) as cursor:
            cursor.execute("SET NOCOUNT OFF")
    except BaseException:
        raw.close()
        raise
    return raw


@contextmanager
def connection(connection_string):
    with closing(connect(connection_string)) as raw:
        try:
            yield SqlServerConnection(raw)
        except BaseException:
            raw.rollback()
            raise
        else:
            raw.commit()


def statement(db, sqlite_query, server_query):
    return server_query if isinstance(db, SqlServerConnection) else sqlite_query


def insert_identity(db, sqlite_query, server_query, params):
    cursor = db.execute(statement(db, sqlite_query, server_query), params)
    if isinstance(db, SqlServerConnection):
        return cursor.fetchone()["id"]
    return cursor.lastrowid


def duplicate_login(error):
    # Unique key errors from SQL Server, either an index or a constraint.
    return (len(error.args) >= 2 and error.args[0] == "23000"
            and any(f"({code})" in str(error.args[1]) for code in (2601, 2627)))


def create_schema(cursor):
    sql = Path(__file__).with_name("schema_sqlserver.sql").read_text(encoding="utf-8")
    cursor.execute(sql)
    while cursor.nextset():
        pass
