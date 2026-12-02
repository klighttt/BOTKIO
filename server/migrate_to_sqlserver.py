"""Copy an existing BOTKIO SQLite database into an empty SQL Server database."""
import argparse
from collections import Counter
from contextlib import closing, contextmanager
import os
from pathlib import Path
import sqlite3

import server
import sqlserver

TABLES = (
    "applied_migrations", "users", "sessions", "admin_unlocks", "user_dark_styles",
    "usage_time", "messages", "activity", "results", "daily_results",
)
IDENTITY_TABLES = {"users", "messages", "activity"}


@contextmanager
def source_snapshot(path):
    # The backup API includes committed changes still present in the SQLite WAL.
    uri = path.resolve(strict=True).as_uri() + "?mode=ro"
    with closing(sqlite3.connect(uri, uri=True)) as source, closing(sqlite3.connect(":memory:")) as copy:
        if not source.execute("SELECT 1 FROM sqlite_schema WHERE type='table' AND name='users'").fetchone():
            raise ValueError("Исходный файл не похож на базу BOTKIO.")
        source.backup(copy)
        copy.row_factory = sqlite3.Row
        if copy.execute("PRAGMA quick_check").fetchone()[0] != "ok":
            raise ValueError("SQLite обнаружила повреждение исходной базы.")
        copy.execute("PRAGMA foreign_keys=ON")
        with copy:
            copy.executescript((Path(__file__).with_name("schema.sql")).read_text(encoding="utf-8"))
            server.migrate_daily_results(copy)
            server.migrate_admin_unlocks(copy)
        actual = {
            row[0] for row in copy.execute(
                "SELECT name FROM sqlite_schema WHERE type='table' AND substr(name,1,7)!='sqlite_'"
            )
        }
        if actual != set(TABLES):
            raise ValueError("Исходная база содержит таблицы, которых нет в схеме переноса.")
        if copy.execute("PRAGMA foreign_key_check").fetchone():
            raise ValueError("В исходной базе есть записи с нарушенными связями.")
        yield copy


def quote_identifier(value):
    return "[" + value.replace("]", "]]") + "]"


def copy_and_verify(source, target):
    database_name = target.execute("SELECT DB_NAME()").fetchone()[0]
    if database_name.lower() in {"master", "tempdb", "model", "msdb"}:
        raise ValueError("Укажите отдельную пользовательскую базу, например BOTKIO.")
    if target.execute("SELECT TOP (1) 1 FROM sys.tables WHERE is_ms_shipped=0").fetchone():
        raise ValueError("Для импорта нужна отдельная пустая база SQL Server.")
    sqlserver.create_schema(target)
    counts = {}
    for table in TABLES:
        columns = [column["name"] for column in source.execute(f"PRAGMA table_info({table})")]
        selected = ",".join(map(quote_identifier, columns))
        source_rows = [tuple(row) for row in source.execute(f"SELECT {selected} FROM {table}")]
        qualified = f"dbo.{quote_identifier(table)}"
        if source_rows:
            placeholders = ",".join("?" for _ in columns)
            identity = table in IDENTITY_TABLES
            if identity:
                target.execute(f"SET IDENTITY_INSERT {qualified} ON")
            try:
                target.executemany(f"INSERT INTO {qualified} ({selected}) VALUES ({placeholders})", source_rows)
            finally:
                if identity:
                    target.execute(f"SET IDENTITY_INSERT {qualified} OFF")
        imported = Counter(tuple(row) for row in target.execute(f"SELECT {selected} FROM {qualified}"))
        if imported != Counter(source_rows):
            raise ValueError(f"Данные таблицы {table} не совпали с исходными.")
        counts[table] = len(source_rows)
    return counts


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", type=Path, default=Path(__file__).with_name("mood.sqlite3"))
    args = parser.parse_args()
    connection_string = os.environ.get("BOTKIO_SQLSERVER")
    if not connection_string:
        parser.error("Задайте строку подключения в переменной BOTKIO_SQLSERVER.")
    try:
        with source_snapshot(args.source) as source, closing(sqlserver.connect(connection_string)) as raw:
            try:
                with closing(raw.cursor()) as target:
                    counts = copy_and_verify(source, target)
                raw.commit()
            except BaseException:
                raw.rollback()
                raise
    except (ValueError, FileNotFoundError, RuntimeError) as error:
        parser.exit(1, f"Перенос прерван: {error}\n")
    except Exception as error:
        # Driver messages may contain sample values from the user's database.
        parser.exit(1, f"Перенос прерван. Ошибка: {type(error).__name__}. Исходный файл не изменён.\n")
    for table, count in counts.items():
        print(f"{table}: {count}")
    print("Перенос завершён. Все строки сверены. Исходный SQLite сохранён.")


if __name__ == "__main__":
    main()
