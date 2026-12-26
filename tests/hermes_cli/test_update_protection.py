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
    archive.verify_data(saved)
    (provider / "memory").unlink()
    with pytest.raises(OSError, match="post_update_integrity"):
        archive.verify_data(saved)


@pytest.mark.parametrize("target", ["body", "identity", "file", "jobs", "database", "new_db", "archive"])
def test_post_update_loss_is_private_and_never_restored(home, target):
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
        archive.verify_data(saved)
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


def test_orphan_recovery_cannot_resume_unverified_backup(home, monkeypatch):
    from hermes_cli import update_cmd_commit as commit, update_cmd_posix_pause, update_cmd_windows, update_pause_record

    writes = []
    monkeypatch.setattr(commit, "_source_backup", None)
    monkeypatch.setattr(commit, "_pause_token", None)
    monkeypatch.setattr(update_cmd_posix_pause, "pause_at_commit_point", lambda: None)
    monkeypatch.setattr(update_pause_record, "write", lambda token: writes.append(dict(token)))
    monkeypatch.setattr(update_cmd_windows, "_resume_unless_torn", lambda token: pytest.fail("unverified restart"))
    commit.bind_pause({"resume_needed": True, "pause_id": "test"})
    commit.ensure_backup()
    commit.ensure_backup()
    held, = writes
    assert held["unverified_backup"] == commit.source_backup()["id"]
    adopted = update_pause_record.merge_into(None, held)
    with pytest.raises(RuntimeError, match="restart blocked"):
        update_cmd_windows._resume_windows_gateways_after_update(adopted)
    with pytest.raises(OSError, match="verification incomplete"):
        commit.bind_pause(adopted)


def test_noop_without_handoff_stops_before_repair(home, monkeypatch):
    from hermes_cli import update_cmd as cmd

    def stop(*, incomplete):
        assert incomplete
        raise SystemExit(1)

    monkeypatch.setattr(cmd, "stop_for_relaunch", stop)
    plan = Namespace(auto_stash_ref=None, parked_branch_switched=False)
    with pytest.raises(SystemExit):
        cmd._finish_already_up_to_date([], "live", "live", plan, gw_input_fn=None, completion_request=None)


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
        archive.verify_data(saved)
        writer.executescript("DELETE FROM messages WHERE id=2;")
        with pytest.raises(OSError, match="post_update_integrity"):
            archive.verify_data(saved)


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
        UPDATE schema_version SET version={SCHEMA_VERSION};
        DELETE FROM state_meta WHERE key='fts_rebuild_progress';
    """)
    archive.verify_data(saved)
    _execute(db, "UPDATE state_meta SET value='lost' WHERE key='receipt';")
    with pytest.raises(OSError, match="post_update_integrity"):
        archive.verify_data(saved)
    _execute(db, "UPDATE state_meta SET value='prior'; UPDATE messages SET body='lost';")
    with pytest.raises(OSError, match="post_update_integrity"):
        archive.verify_data(saved)


def test_config_version_migration_preserves_user_settings(home):
    from hermes_cli.config_defaults import DEFAULT_CONFIG

    path = home / "profiles" / "other" / "config.yaml"
    saved = archive.capture()
    version = DEFAULT_CONFIG["_config_version"]
    path.write_text(f"_config_version: {version}\nmodel: {{}}\nadded: 1")
    archive.verify_data(saved)
    path.write_text(f"_config_version: {version}\nmodel: changed")
    with pytest.raises(OSError, match="post_update_integrity"):
        archive.verify_data(saved)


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
            archive.verify_data(saved)
    else:
        archive.verify_data(saved)


def test_gateway_identity_waits_for_new_status(home, monkeypatch):
    statuses = iter([{"pid": 4, "code_sha": "old"}, {"pid": 5, "code_sha": "abc"}])
    monkeypatch.setattr(archive, "live_gateway_pid_for_home", lambda home: 5)
    monkeypatch.setattr(archive, "read_runtime_status", lambda path: next(statuses))
    monkeypatch.setattr(archive, "time", Namespace(monotonic=lambda: 0, sleep=lambda delay: None))
    archive.verify_gateways("abc", [{"kind": "gateway", "pid": 4, "profile": "other"}])
    monkeypatch.setattr(archive, "read_runtime_status", lambda path: {"pid": 5, "code_sha": "wrong"})
    with pytest.raises(ValueError, match="Unverified gateway"):
        archive._wait_gateway(home, "abc", timeout=0)


@pytest.mark.parametrize("platform", ["posix", "windows"])
@pytest.mark.parametrize("loss", [None, "message", "user_file"])
def test_completion_checks_idle_home_before_any_resume(home, monkeypatch, platform, loss):
    from hermes_cli import main, source_completion, update_cmd, update_completion as completion
    from hermes_cli import update_receipt as receipt, update_launch_files, venv_sync

    profile = home / "profiles" / "other"
    marker = profile / ".clean_shutdown"
    marker.touch()
    ticker = profile / "cron" / "ticker_last_success"
    ticker.write_text("old")
    output = profile / ".update_output.txt"
    output.write_text("fetch")
    receipt_file = profile / "logs" / "update_receipts" / "latest.json"
    receipt_file.parent.mkdir(parents=True)
    receipt_file.write_text("{}")
    user_file = profile / "memories" / ".update_output.txt"
    user_file.write_text("user content")
    saved = archive.capture()
    events = []
    token = {"platform": platform, "resume_needed": True, "unverified_backup": saved["id"]}
    monkeypatch.setattr("hermes_cli.update_pause_record.write", lambda token: None)

    def maintenance(root, *, after_dependencies, **kwargs):
        after_dependencies()
        assert marker.exists() and ticker.read_text() == "old"
        output.write_text("post-migration output")
        receipt_file.write_text('{"outcome": "running"}')
        if loss == "message":
            _execute(home / "state.db", "DELETE FROM messages;")
        if loss == "user_file":
            user_file.unlink()
        events.append("maintenance")
        return True

    def resume(paused):
        if paused["resume_needed"]:
            assert events == ["maintenance"]
            assert "unverified_backup" not in paused
            marker.unlink()
            ticker.write_text("new")
            paused["resume_needed"] = False
            events.append("restart")

    monkeypatch.setattr(main, "PROJECT_ROOT", home.parent)
    monkeypatch.setattr(main, "_resume_windows_gateways_after_update", resume)
    monkeypatch.setattr(update_cmd, "_resume_windows_gateways_after_update", resume)
    monkeypatch.setattr(update_cmd, "_sweep_bytecode_after_update", lambda branch: None)
    monkeypatch.setattr(update_cmd, "_fleet_restart_skip_reason", lambda plan: "fixture")
    monkeypatch.setattr(update_cmd, "_pending_fleet_restart_needed", lambda: False)
    monkeypatch.setattr(update_launch_files, "refresh_launch_files", lambda: None)
    monkeypatch.setattr(venv_sync, "clear_completion", lambda root: None)
    monkeypatch.setattr(source_completion, "complete_source_checkout", maintenance)
    monkeypatch.setattr(receipt, "persist_running_receipt", lambda: None)
    monkeypatch.setattr(receipt, "_current", ContextVar("test", default=None))
    monkeypatch.setattr(receipt, "finalize_pending_update_receipt", lambda code, reason: None)
    monkeypatch.setattr(completion, "_read_terminal_receipt", lambda request: {"outcome": "partial" if loss else "success"})
    monkeypatch.setattr(completion, "_report_unbuilt_desktop", lambda request: None)
    result = home.parent / "result.json"
    code = completion._finish({
        "receipt": {"update_id": "test", "steps": []}, "plan": {"runtimes": []},
        "backup": saved, "gateway_mode": False, "windows_resume": token,
        "source": str(home.parent), "branch": "live", "expected_sha": "a" * 40,
        "desktop": False, "assume_yes": True, "snapshot_id": None, "pre_update_version": None,
        "sibling_snapshots": {},
    }, result)
    assert code == int(bool(loss))
    assert events == (["maintenance"] if loss else ["maintenance", "restart"])
    assert json.loads(result.read_text())["verified_backup"] == (None if loss else saved["id"])


@pytest.mark.parametrize("loss", [False, True])
def test_staged_verification_precedes_launch(home, monkeypatch, loss):
    from hermes_cli import update_lock, update_receipt

    saved = archive.capture()
    events = []
    data = {"sha": "a" * 40, "previous_sha": "b" * 40, "previous": "old", "backup": saved}
    monkeypatch.setattr(staged, "_refuse_elevated", lambda: None)
    monkeypatch.setattr(staged, "activate", lambda *args: data)
    monkeypatch.setattr(staged, "consume_marker", lambda path: True)
    monkeypatch.setattr(staged, "_marker", lambda root: root / "pending")
    monkeypatch.setattr(staged, "candidate_python", lambda root: "synthetic")
    monkeypatch.setattr(staged, "clean_env", lambda: {})
    monkeypatch.setattr(staged, "recover_gateway", lambda *args, **kw: pytest.fail("unexpected recovery"))
    monkeypatch.setattr(update_lock, "UpdateLock", lambda: Namespace(acquire=lambda: True, release=lambda: None))
    monkeypatch.setattr(update_receipt, "begin_update_receipt", lambda: None)
    monkeypatch.setattr(update_receipt, "finalize_update_receipt", events.append)
    if loss:
        (home / "auth.json").unlink()

    def run(command, **kwargs):
        if "input" in kwargs:
            events.append("verify")
            archive.verify_data(json.loads(kwargs["input"]))
        elif "-m" in command:
            events.append("launch")
        else:
            events.append("identity")

    monkeypatch.setattr(staged, "subprocess", Namespace(run=run))
    args = Namespace(stage=None, activate_stage="token")
    if loss:
        with pytest.raises(OSError, match="post_update_integrity"):
            staged.run_stage_command(args, home.parent)
        assert events == ["verify", "failed"]
    else:
        staged.run_stage_command(args, home.parent)
        assert events == ["verify", "launch", "identity", "success"]


def test_version_33_preserves_session_content(home):
    from hermes_state import SessionDB

    db = home / "profiles" / "other" / "state.db"
    db.unlink()
    SessionDB(db_path=db).close()
    _execute(db, """
        UPDATE schema_version SET version=32;
        INSERT INTO sessions(id,source,started_at) VALUES('parent','cli',1);
        INSERT INTO sessions(id,source,parent_session_id,started_at,model_config)
        VALUES('child','subagent','parent',2,'{"user":"kept"}');
    """)
    saved = archive.capture()
    archive.verify_data(saved)
    with closing(connect_tracked(db)) as conn:
        config, = conn.execute("SELECT model_config FROM sessions WHERE id='child'").fetchone()
        assert json.loads(config) == {"user": "kept", "_delegate_from": "parent"}
    _execute(db, "UPDATE sessions SET model_config='{}' WHERE id='child';")
    with pytest.raises(OSError, match="post_update_integrity"):
        archive.verify_data(saved)


def test_zip_identity_comes_from_the_installed_archive(home, monkeypatch):
    from hermes_cli import source_stamp, version_info

    root = home.parent / "checkout"
    root.mkdir()
    monkeypatch.setattr(version_info, "_resolve_stamp_file", lambda: root / "install-stamp.json")
    monkeypatch.setattr(source_stamp, "_git_version_info", lambda *args, **kwargs: None)
    with pytest.raises(ValueError, match="Missing ZIP"):
        source_stamp.write_source_stamp(root, archive_commit="")
    source_stamp.write_source_stamp(root, archive_commit="a" * 40)
    assert version_info._stamp_version_info().commit == "a" * 40


def test_retired_scanner_keys_only(home):
    from hermes_cli.config_defaults import DEFAULT_CONFIG

    path = home / "profiles" / "other" / "config.yaml"
    path.write_text("_config_version: 49\nsecurity: {tirith_enabled: true, redact_secrets: true}")
    saved = archive.capture()
    header = f"_config_version: {DEFAULT_CONFIG['_config_version']}\n"
    path.write_text(header + "security: {redact_secrets: true}")
    archive.verify_data(saved)
    path.write_text(header + "security: {}")
    with pytest.raises(OSError, match="post_update_integrity"):
        archive.verify_data(saved)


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
