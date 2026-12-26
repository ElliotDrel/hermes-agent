"""Synthetic homes only. Never build, promote, launch or operate a real gateway."""

from argparse import Namespace
from contextlib import closing
from contextvars import ContextVar
import json
from pathlib import Path
from zipfile import ZipFile

import pytest

from hermes_cli import update_pin_stage as staged
from hermes_cli.sqlite_safe_read import connect_tracked
from hermes_cli.update_protection import archive


def _execute(path, sql):
    with closing(connect_tracked(path)) as db, db:
        db.executescript(sql)


@pytest.fixture
def home(tmp_path, monkeypatch):
    root = tmp_path / "data"
    profile = root / "profiles" / "other"
    profile.mkdir(parents=True)
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    monkeypatch.setenv("HERMES_HOME", str(profile))
    monkeypatch.setattr(archive, "live_gateway_pid_for_home", lambda home: None)
    monkeypatch.setattr(archive.update_receipt, "_socket_identity", lambda home: None)
    monkeypatch.setattr(archive, "foreign_state_db_holders", lambda path: [])
    (root / "auth.json").write_text('{"token":"sensitive"}')
    (profile / "config.yaml").write_text("model: {}")
    (profile / "cron").mkdir()
    (profile / "cron" / "jobs.json").write_text('[{"id":"1","prompt":"prior"}]')
    (profile / "memories").mkdir()
    (profile / "memories" / "USER.md").write_text("saved memory")
    for path in (root / "state.db", profile / "state.db", profile / "tasks.sqlite"):
        _execute(path, """
            CREATE TABLE messages(id INTEGER PRIMARY KEY, body TEXT, extra BLOB);
            INSERT INTO messages VALUES(1, 'prior', NULL);
            CREATE TABLE pairs(a TEXT, b TEXT, PRIMARY KEY(a,b)) WITHOUT ROWID;
            INSERT INTO pairs VALUES ('x', 'y');
        """)
    return root


def _zip(home, saved):
    return home.parent / ".hermes-update-backups" / saved["id"] / "home.zip"


def test_verified_full_archive_preserves_previous_and_accepts_additions(home, monkeypatch):
    provider = home.parent / "provider"
    provider.mkdir()
    (provider / "memory").write_text("history")
    monkeypatch.setattr(archive.backup, "_collect_memory_provider_external_paths", lambda **kw: [provider])
    first = archive.capture()
    saved = archive.capture()
    assert first["id"] != saved["id"]
    with ZipFile(_zip(home, first)) as zf:
        assert zf.testzip() is None
        assert {"auth.json", "state.db", "profiles/other/state.db", "profiles/other/tasks.sqlite",
                "_external/provider/memory"} <= set(zf.namelist())
    _execute(home / "state.db", """
        ALTER TABLE messages ADD COLUMN created INTEGER;
        INSERT INTO messages VALUES(2, 'new', x'FF', 3);
    """)
    (home / "new.txt").write_text("new")
    archive.verify_after(saved, "abc", [])
    (provider / "memory").unlink()
    with pytest.raises(OSError, match="post_update_integrity"):
        archive.verify_after(saved, "abc", [])


@pytest.mark.parametrize("target", ["body", "identity", "file", "jobs", "database", "new_db", "archive", "gateway"])
def test_post_update_loss_is_private_and_never_restored(home, target, monkeypatch):
    monkeypatch.setattr(archive, "time", Namespace(monotonic=iter([0, 16]).__next__))
    saved = archive.capture()
    path = _zip(home, saved)
    profile = home / "profiles" / "other"
    if target == "body":
        _execute(profile / "state.db", "UPDATE messages SET body='sensitive';")
    elif target == "identity":
        _execute(profile / "tasks.sqlite", "UPDATE messages SET id=2;")
    elif target == "file":
        (profile / "memories" / "USER.md").unlink()
    elif target == "jobs":
        (profile / "cron" / "jobs.json").write_text('[{"id":"1","prompt":"lost"}]')
    elif target == "database":
        (home / "state.db").write_bytes(b"broken")
    elif target == "new_db":
        (home / "new.db").write_bytes(b"broken")
    elif target == "archive":
        path.write_bytes(b"broken")
    with pytest.raises(OSError, match="post_update_integrity") as failure:
        archive.verify_after(saved, "abc", ["other"] if target == "gateway" else [])
    assert "sensitive" not in str(failure.value)
    assert path.exists() and (path.parent / "verification.txt").exists()
    if target == "file":
        assert not (profile / "memories" / "USER.md").exists()


@pytest.mark.parametrize("fault", ["lock", "omission", "corrupt", "late_write", "holder", "tracked"])
def test_backup_blocks_on_incomplete_or_unsafe_state(home, monkeypatch, fault):
    original = archive.backup._write_full_zip_backup_locked

    def write(path, *args, **kwargs):
        if fault == "lock":
            raise SystemExit(2)
        if fault == "omission":
            kwargs["inventory"].pop()
        result = original(path, *args, **kwargs)
        if fault == "corrupt":
            path.write_bytes(b"broken")
        if fault == "late_write":
            _execute(home / "state.db", "UPDATE messages SET body='later';")
        return result

    monkeypatch.setattr(archive.backup, "_write_full_zip_backup_locked", write)
    if fault == "holder":
        monkeypatch.setattr(archive, "foreign_state_db_holders", lambda path: [(42, "writer")])
    if fault == "tracked":
        (home.parent / ".git").mkdir()
    with pytest.raises(OSError, match="pre_update_backup"):
        archive.capture()


def test_staged_backup_failure_precedes_rename(home, monkeypatch):
    from gateway import status
    from hermes_cli import update_cmd_windows

    root = home.parent / "installed"
    root.mkdir()
    monkeypatch.setattr(staged, "_refuse_elevated", lambda: None)
    monkeypatch.setattr(staged, "_require_owner", lambda root: None)
    monkeypatch.setattr(staged, "_validate", lambda *args: None)
    monkeypatch.setattr(staged, "load_pending", lambda *args: {"candidate": str(root.parent / "candidate")})
    monkeypatch.setattr(status, "get_running_pid", lambda: None)
    monkeypatch.setattr(update_cmd_windows, "_detect_venv_python_processes", lambda **kw: [])
    monkeypatch.setattr(staged, "rename_with_retry", lambda *args: pytest.fail("renamed without a backup"))
    monkeypatch.setattr(archive.backup, "_write_full_zip_backup_locked", lambda *args, **kw: None)
    with pytest.raises(OSError, match="pre_update_backup"):
        staged.activate(root, "token")


def test_regular_backup_follows_pause_and_blocks_checkout(home, monkeypatch):
    from hermes_cli import update_cmd as cmd

    events = []
    commit = cmd._commit
    monkeypatch.setattr(commit, "_source_backup", None)
    monkeypatch.setattr(commit, "_run_start", None)
    monkeypatch.setattr(commit, "load_post_move_modules", lambda: None)
    monkeypatch.setattr(commit, "disarm_commit_obligations", lambda: None)
    monkeypatch.setattr(cmd._posix_pause, "pause_at_commit_point", lambda: events.append("pause"))
    monkeypatch.setattr(archive.backup, "_write_full_zip_backup_locked", lambda *a, **kw: events.append("backup"))
    refused = commit.arm_commit_point([], home.parent, "abc")
    assert "pre_update_backup" in refused
    assert events == ["pause", "backup"]


@pytest.mark.parametrize("pending", [True, False])
def test_current_checkout_only_backs_up_for_pending_repair(home, monkeypatch, pending):
    from hermes_cli import update_cmd as cmd, venv_sync

    marker = home.parent / "repair"
    if pending:
        marker.touch()
    monkeypatch.setattr(cmd, "_m", lambda: Namespace(PROJECT_ROOT=home.parent))
    monkeypatch.setattr(cmd, "_capture_head_sha", lambda *args: "abc")
    monkeypatch.setattr(cmd._commit, "_source_backup", None)
    monkeypatch.setattr(cmd._commit, "past_commit_point", lambda: False)
    monkeypatch.setattr(cmd, "_pending_fleet_restart_needed", lambda: False)
    monkeypatch.setattr(venv_sync, "completion_pending_path", lambda root: marker)
    monkeypatch.setattr(cmd._posix_pause, "pause_at_commit_point", lambda: None)
    completed = []
    monkeypatch.setattr(cmd, "_complete_source_update", lambda request: completed.append(cmd._commit.source_backup()))
    plan = Namespace(auto_stash_ref=None, parked_branch_switched=False, upstream_checked=True)
    cmd._finish_already_up_to_date([], "live", "live", plan, gw_input_fn=None, completion_request={"gateway_mode": False})
    assert len(completed) == int(pending)
    assert len(list(home.parent.glob(".hermes-update-backups/*/home.zip"))) == int(pending)


def test_missing_fresh_verification_blocks_success(home, monkeypatch):
    from hermes_cli import update_cmd as cmd, update_stage

    monkeypatch.setattr(cmd._commit, "_source_backup", {"id": "expected"})
    monkeypatch.setattr(cmd, "_unrestored_autostash_notice", lambda: None)
    monkeypatch.setattr(update_stage, "publish_stage", lambda *args: None)
    monkeypatch.setattr(cmd, "_write_fleet_restart_pending_marker", lambda **kw: None)
    monkeypatch.setattr(cmd, "_accept_completion_pm_receipt", lambda *args: None)
    monkeypatch.setattr(cmd, "run_completion", lambda request: {"exit_code": 0, "verified_backup": "wrong"})
    monkeypatch.setattr(cmd._completion_receipt, "owe_followup", lambda *args: None)
    with pytest.raises(SystemExit) as exc:
        cmd._complete_source_update({"receipt": {"update_id": "test"}, "windows_resume": None,
                                     "expected_sha": "a" * 40, "backup": {"id": "expected"}})
    assert exc.value.code == 1


def test_wal_rows_included_and_additions_allowed(home):
    with closing(connect_tracked(home / "state.db")) as writer:
        writer.executescript("""
            PRAGMA journal_mode=WAL;
            INSERT INTO messages VALUES (2, 'in WAL', NULL);
        """)
        saved = archive.capture()
        writer.executescript("INSERT INTO messages VALUES (3, 'after update', NULL);")
        archive.verify_after(saved, "abc", [])
        writer.executescript("DELETE FROM messages WHERE id=2;")
        with pytest.raises(OSError, match="post_update_integrity"):
            archive.verify_after(saved, "abc", [])


def test_derived_indexes_and_startup_metadata_do_not_hide_durable_loss(home):
    from hermes_state_common import SCHEMA_VERSION

    db = home / "state.db"
    _execute(db, f"""
        CREATE VIRTUAL TABLE messages_fts USING fts5(body, content='messages', content_rowid='id');
        CREATE VIRTUAL TABLE messages_fts_trigram USING fts5(body, tokenize='trigram');
        INSERT INTO messages_fts_trigram VALUES ('prior');
        CREATE TABLE runtime_epoch(singleton INTEGER PRIMARY KEY, epoch INTEGER, instance_id TEXT);
        INSERT INTO runtime_epoch VALUES (1,1,'old');
        CREATE TABLE schema_version(version INTEGER NOT NULL);
        INSERT INTO schema_version VALUES ({SCHEMA_VERSION - 1});
        CREATE TABLE state_meta(key TEXT PRIMARY KEY, value TEXT);
        INSERT INTO state_meta VALUES ('fts_rebuild_progress','5'), ('receipt','prior');
    """)
    (home / "channel_directory.json").write_text('{"updated_at":1}')
    (home / "backups").mkdir()
    saved = archive.capture()
    assert "backups" in _zip(home, saved).with_name("verification.txt").read_text()
    _execute(db, f"""
        DROP TABLE messages_fts_trigram;
        INSERT INTO messages_fts(messages_fts) VALUES ('rebuild');
        UPDATE runtime_epoch SET epoch=epoch+1, instance_id='new';
        UPDATE schema_version SET version={SCHEMA_VERSION};
        DELETE FROM state_meta WHERE key='fts_rebuild_progress';
    """)
    (home / "channel_directory.json").write_text('{"updated_at":2}')
    archive.verify_after(saved, "abc", [])
    _execute(db, "UPDATE state_meta SET value='lost' WHERE key='receipt';")
    with pytest.raises(OSError, match="post_update_integrity"):
        archive.verify_after(saved, "abc", [])
    _execute(db, "UPDATE state_meta SET value='prior'; UPDATE messages SET body='lost';")
    with pytest.raises(OSError, match="post_update_integrity"):
        archive.verify_after(saved, "abc", [])


def test_config_version_migration_preserves_user_settings(home):
    from hermes_cli.config_defaults import DEFAULT_CONFIG

    path = home / "profiles" / "other" / "config.yaml"
    saved = archive.capture()
    version = DEFAULT_CONFIG["_config_version"]
    path.write_text(f"_config_version: {version}\nmodel: {{}}\nadded: 1")
    archive.verify_after(saved, "abc", [])
    path.write_text(f"_config_version: {version}\nmodel: changed")
    with pytest.raises(OSError, match="post_update_integrity"):
        archive.verify_after(saved, "abc", [])


@pytest.mark.parametrize("custom", [False, True])
def test_bundled_replacement_must_preserve_local_edits(home, monkeypatch, custom):
    from tools import skills_sync as sync

    bundled = home.parent / "source"
    monkeypatch.setattr(sync, "_get_bundled_dir", lambda: bundled)
    src = bundled / "demo"
    dest = home / "profiles" / "other" / "skills" / "demo"
    for path in (src, dest):
        path.mkdir(parents=True)
        (path / "SKILL.md").write_text("v1")
    manifest = dest.parent / ".bundled_manifest"
    manifest.write_text("demo:" + sync.dir_hash(src))
    if custom:
        (dest / "SKILL.md").write_text("user edits")
    saved = archive.capture()
    for path in (src, dest):
        (path / "SKILL.md").write_text("v2")
    manifest.write_text("demo:" + sync.dir_hash(src))
    if custom:
        with pytest.raises(OSError, match="post_update_integrity"):
            archive.verify_after(saved, "abc", [])
    else:
        archive.verify_after(saved, "abc", [])


def test_staged_identity_waits_for_new_status(home, monkeypatch):
    saved = archive.capture()
    statuses = iter([{"pid": 4, "code_sha": "old"}, {"pid": 5, "code_sha": "abc"}])
    monkeypatch.setattr(archive, "live_gateway_pid_for_home", lambda home: 5)
    monkeypatch.setattr(archive, "read_runtime_status", lambda path: next(statuses))
    monkeypatch.setattr(archive, "time", Namespace(monotonic=lambda: 0, sleep=lambda delay: None))
    archive.verify_after(saved, "abc")


def test_completion_does_not_report_success_after_data_loss(home, monkeypatch):
    from hermes_cli import update_cmd, update_completion as completion, update_receipt as receipt

    saved = archive.capture()
    status = []
    monkeypatch.setattr(completion, "_complete_selected", lambda request: True)
    monkeypatch.setattr(update_cmd, "_resume_windows_gateways_after_update", lambda token: None)
    monkeypatch.setattr(update_cmd, "_write_gateway_update_exit_code", status.append)
    monkeypatch.setattr(receipt, "persist_running_receipt", lambda: None)
    monkeypatch.setattr(receipt, "_current", ContextVar("test", default=None))
    monkeypatch.setattr(receipt, "finalize_pending_update_receipt", lambda code, reason: status.append(code))
    monkeypatch.setattr(completion, "_read_terminal_receipt", lambda request: {"outcome": "partial"})
    _execute(home / "state.db", "DELETE FROM messages;")
    result = home.parent / "result.json"
    code = completion._finish({
        "receipt": {"update_id": "test", "steps": []}, "plan": {"runtimes": []},
        "backup": saved, "gateway_mode": True, "windows_resume": None,
    }, result)
    assert code == 1 and status == [1, False]
    assert json.loads(result.read_text())["verified_backup"] is None
