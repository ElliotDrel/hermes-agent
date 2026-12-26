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
    # FTS virtual and shadow tables are derived. Compare messages by ID once.
    return {name for _, name, kind, *_ in db.execute(f"PRAGMA {schema}.table_list")
            if kind == "table" and not name.startswith("sqlite_")}


def migrate_state(path: Path) -> None:
    """Run the gateway's own schema migration before any gateway can write session data."""
    from hermes_state_common import SCHEMA_VERSION

    with closing(connect_tracked(path.as_uri() + "?mode=ro", uri=True)) as db:
        if not {"schema_version", "sessions"} <= _tables(db, "main"):
            return
        version, = db.execute("SELECT version FROM schema_version").fetchone()
    if version > SCHEMA_VERSION:
        raise ValueError("Newer session schema")
    from hermes_state import SessionDB
    SessionDB(db_path=path).close()
    with closing(connect_tracked(path.as_uri() + "?mode=ro", uri=True)) as db:
        if db.execute("SELECT version FROM schema_version").fetchall() != [(SCHEMA_VERSION,)]:
            raise ValueError("Session migration incomplete")


def _check_table(db: sqlite3.Connection, table: str, *, exact: bool, state: bool) -> None:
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
        names = {col.lower() for col in live}
        alias = next((c for c in ("rowid", "_rowid_", "oid") if _quote(c) not in names), None)
        if alias is None:
            raise ValueError(f"Cannot verify {table}: all SQLite rowid aliases are shadowed")
        columns.insert(0, alias)
    conditions = {col: f"n.{col} IS o.{col} COLLATE BINARY AND typeof(n.{col}) = typeof(o.{col})"
                  for col in columns}
    if state and not exact and table == "messages" and '"message_uid"' in columns:
        # SessionDB fills only NULL UIDs, in bounded chunks. Existing IDs are immutable.
        uid = conditions['"message_uid"']
        conditions['"message_uid"'] = (
            f"({uid} OR (o.message_uid IS NULL AND typeof(n.message_uid)='text' "
            "AND length(CAST(n.message_uid AS BLOB))=32 AND n.message_uid NOT GLOB '*[^0-9a-f]*'))")
    predicate = " AND ".join(conditions.values())
    where = ""
    if state and not exact:
        if table == "sessions" and '"model_config"' in columns and "schema_version" in _tables(db, "saved"):
            # v33 adds exactly one delegate field to previously untagged subagent rows.
            old = db.execute("SELECT version FROM saved.schema_version").fetchone()[0]
            new = db.execute("SELECT version FROM main.schema_version").fetchone()[0]
            if old < 33 <= new:
                expected = """CASE WHEN o.source='subagent' AND o.parent_session_id IS NOT NULL
                    AND json_valid(coalesce(o.model_config,'{}'))
                    AND json_extract(coalesce(o.model_config,'{}'),'$._delegate_from') IS NULL
                    AND NOT EXISTS (SELECT 1 FROM saved.sessions p WHERE p.id=o.parent_session_id
                                    AND p.source='subagent' AND p.end_reason='compression')
                    THEN json_set(coalesce(o.model_config,'{}'),'$._delegate_from',o.parent_session_id)
                    ELSE o.model_config END"""
                predicate = predicate.replace('o."model_config"', f"({expected})")
        elif table == "schema_version" and columns == ["rowid", '"version"']:
            from hermes_state_common import SCHEMA_VERSION
            predicate = f"n.rowid=o.rowid AND (n.version=o.version OR (n.version={SCHEMA_VERSION} AND n.version>o.version))"
        elif table == "state_meta":
            # FTS and message UID cursors can advance or disappear on completion.
            where = ("(o.key IS NULL OR o.key NOT IN ('fts_storage_version','fts_rebuild_high_water',"
                     "'fts_rebuild_progress','fts_tool_full_content_high_water','fts_stale','fts_rebuild_deferral',"
                     "'message_uid_backfill_id')) AND ")
    missing = db.execute(
        f"SELECT 1 FROM saved.{name} o WHERE {where}NOT EXISTS "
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
            parts = Path(member).parts
            state = parts == ("state.db",) or (len(parts) == 3 and parts[0] == "profiles" and parts[2] == "state.db")
            for table in before:
                _check_table(db, table, exact=exact, state=state)
