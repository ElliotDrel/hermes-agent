"""Compare SQLite rows in place, including committed WAL content, without loading a DB into RAM."""

from contextlib import closing
from pathlib import Path
import shutil
import sqlite3
from zipfile import ZipFile

from hermes_cli.backup_staging import staged_backup_file
from hermes_cli.sqlite_safe_read import connect_tracked


def _quote(name: str) -> str:
    return '"' + name.replace('"', '""') + '"'


def _tables(db: sqlite3.Connection, schema: str) -> set[str]:
    # FTS shadow tables are generated indexes. Check the virtual table's visible records instead.
    return {name for _, name, kind, *_ in db.execute(f"PRAGMA {schema}.table_list")
            if kind in {"table", "virtual"} and not name.startswith("sqlite_")}


def _check_table(db: sqlite3.Connection, table: str, *, exact: bool) -> None:
    name = _quote(table)
    fields = list(db.execute(f"PRAGMA saved.table_info({name})"))
    columns = [_quote(row[1]) for row in fields]
    live = [_quote(row[1]) for row in db.execute(f"PRAGMA main.table_info({name})")]
    if not columns or not set(columns) <= set(live) or (exact and live != columns):
        raise ValueError(f"Columns changed in {table}")
    # A declared key is part of the comparison. Without one, include the implicit ID so
    # two identical rows cannot both be satisfied by a single surviving copy.
    keys = [row for row in fields if row[5]]
    # SQLite permits duplicate NULL keys in a rowid table, even with a declared PK.
    if not keys or (any(not row[3] for row in keys)
                    and db.execute(f"SELECT 1 FROM saved.{name} WHERE " + " OR ".join(
                        f"{_quote(row[1])} IS NULL" for row in keys) + " LIMIT 1").fetchone()):
        columns.insert(0, next(c for c in ('rowid', '_rowid_', 'oid') if _quote(c) not in columns))
    predicate = " AND ".join(
        f"n.{col} IS o.{col} COLLATE BINARY AND typeof(n.{col}) = typeof(o.{col})"
        for col in columns)
    missing = db.execute(
        f"SELECT 1 FROM saved.{name} o WHERE NOT EXISTS "
        f"(SELECT 1 FROM main.{name} n WHERE {predicate}) LIMIT 1").fetchone()
    if missing or (exact and db.execute(
            f"SELECT (SELECT count(*) FROM saved.{name}) != (SELECT count(*) FROM main.{name})"
    ).fetchone()[0]):
        raise ValueError(f"Records changed in {table}")


def compare_database(archive: ZipFile, member: str, path: Path, directory: Path, *, exact: bool) -> None:
    with staged_backup_file(directory, "snapshot.db") as saved:
        with archive.open(member) as src, saved.open("xb") as dst:
            shutil.copyfileobj(src, dst, 1024 * 1024)
        if not saved.stat().st_size or not path.stat().st_size:
            raise ValueError("Empty SQLite database")
        with closing(connect_tracked(path.as_uri() + "?mode=ro", uri=True)) as db:
            db.execute("PRAGMA query_only=ON")
            db.execute("ATTACH DATABASE ? AS saved", (saved.as_uri() + "?immutable=1",))
            db.execute("BEGIN")
            for schema in ("saved", "main"):
                if db.execute(f"PRAGMA {schema}.integrity_check").fetchall() != [("ok",)]:
                    raise ValueError(f"Failed SQLite integrity check ({schema})")
            before, after = _tables(db, "saved"), _tables(db, "main")
            if not before <= after or (exact and before != after):
                raise ValueError("SQLite tables changed")
            for table in before:
                _check_table(db, table, exact=exact)
