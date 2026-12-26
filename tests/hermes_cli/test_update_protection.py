"""Synthetic homes only. Never build, promote, launch or operate a real gateway."""

from argparse import ArgumentParser, Namespace
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing, redirect_stderr
from contextvars import ContextVar
from io import StringIO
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


def _assert_parked(command=None, reason="Gateway start blocked"):
    from gateway.restart import GATEWAY_FATAL_CONFIG_EXIT_CODE
    from hermes_cli.update_pause_record import guard_gateway_start

    stderr = StringIO()
    with redirect_stderr(stderr), pytest.raises(SystemExit) as failure:
        guard_gateway_start(command)
    assert failure.value.code == GATEWAY_FATAL_CONFIG_EXIT_CODE
    assert reason in stderr.getvalue()
    return stderr.getvalue()


def _check_concurrent_start():
    # The pause mutex is reentrant within the updater thread.
    with ThreadPoolExecutor(max_workers=1) as worker:
        worker.submit(_assert_parked, ["gateway", "run"], "busy").result()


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
    monkeypatch.setattr(archive.backup, "_write_full_zip_backup_locked", lambda *args, **kw: _check_concurrent_start())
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
    def write(*args, **kwargs):
        _check_concurrent_start()
        events.append("backup")

    monkeypatch.setattr(archive.backup, "_write_full_zip_backup_locked", write)
    refused = commit.arm_commit_point([], home.parent, "abc", pre="old", target="abc", stash=None)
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
    import atexit
    from hermes_cli import update_cmd_commit as commit, update_cmd_posix_pause, update_cmd_windows, update_pause_record

    writes = []
    monkeypatch.setattr(commit, "_source_backup", None)
    monkeypatch.setattr(commit, "_pause_token", None)
    monkeypatch.setattr(update_cmd_posix_pause, "pause_at_commit_point", lambda: None)
    monkeypatch.setattr(update_pause_record, "write", lambda token: writes.append(dict(token)))
    monkeypatch.setattr(update_cmd_windows, "_resume_unless_torn", lambda token: pytest.fail("unverified restart"))
    commit.bind_pause({"resume_needed": True, "pause_id": "test"})
    commit.ensure_backup(home.parent, "a" * 40)
    commit.ensure_backup(home.parent, "a" * 40)
    held, = writes
    assert held["unverified_backup"] == commit.source_backup()["id"]
    adopted = update_pause_record.merge_into(None, held)
    unregistered = []
    monkeypatch.setattr(atexit, "unregister", unregistered.append)
    with pytest.raises(RuntimeError, match="restart blocked"):
        update_cmd_windows._resume_windows_gateways_after_update(adopted)
    assert unregistered == [update_cmd_windows._resume_windows_gateways_after_update]
    with pytest.raises(OSError, match="verification incomplete"):
        commit.bind_pause(adopted)


@pytest.mark.parametrize("case", [
    "target", "original", "changed", "wrong", "tampered", "unsafe", "linked", "profile", "loss", "zip", "zip_old",
    "zip_build"])
def test_interrupted_update_reuses_only_the_held_archive(home, monkeypatch, case):
    from hermes_cli import gitlock, update_cmd as cmd, update_pause_record as pause, update_proxy_env, update_stage

    checkout = home.parent / "source"
    (checkout / ".git").mkdir(parents=True)
    original, target = "b" * 40, "a" * 40
    monkeypatch.setattr(pause, "install_root", lambda: checkout)
    monkeypatch.setattr(pause, "_live_update_elsewhere", lambda: False)
    monkeypatch.setattr(pause, "identity_is_live", lambda ident: False)
    monkeypatch.setattr(pause, "head_sha", lambda root: original)
    monkeypatch.setattr(pause, "tracked_changes", lambda root: [])
    monkeypatch.setattr(cmd._commit, "_source_backup", None)
    monkeypatch.setattr(cmd._commit, "_pause_token", None)
    monkeypatch.setattr(cmd._posix_pause, "pause_at_commit_point", lambda: None)
    monkeypatch.setattr(archive.update_receipt, "_current", ContextVar("test", default=None))
    # Even an update with zero gateways must leave the original evidence recoverable.
    cmd._commit.bind_pause({})
    mode = "zip" if case.startswith("zip") else "git"
    if mode == "zip":
        from hermes_cli import source_stamp, version_info
        monkeypatch.setattr(version_info, "_resolve_stamp_file", lambda: checkout / "install-stamp.json")
        source_stamp.write_source_stamp(checkout, archive_commit=target if case == "zip" else original)
        if case == "zip_build":
            monkeypatch.setattr(version_info, "_stamp_version_info",
                                lambda: Namespace(source="commit-build", commit=target))
    cmd._commit.ensure_backup(checkout, target, mode=mode)
    saved = cmd._commit.source_backup()
    path = _zip(home, saved)
    monkeypatch.setattr(pause, "_resume_claimed", lambda *a: pytest.fail("unverified orphan restart"))
    pause.sync(pause.read()["token"])
    pause.recover(["status"])
    assert pause.read()["token"]["unverified_backup"] == saved["id"]
    head = {"original": original, "changed": original, "wrong": "c" * 40}.get(case, target)
    monkeypatch.setattr(pause, "head_sha", lambda root: head)
    if case == "changed":
        monkeypatch.setattr(pause, "tracked_changes", lambda root: ["different.py"])
    elif case == "tampered":
        path.write_bytes(b"bad")
    elif case == "unsafe":
        path.with_name(f"recovery-{target}.json").write_text("{}")
    elif case == "linked":
        (home.parent / "duplicate.zip").hardlink_to(path)
    elif case == "profile":
        monkeypatch.setenv("HERMES_HOME", str(home))
    elif case == "loss":
        (home / "auth.json").unlink()

    monkeypatch.setattr(cmd, "_m", lambda: Namespace(
        PROJECT_ROOT=checkout, _resolve_update_branch=lambda args: "live",
        _desktop_packaged_executable=lambda directory: None,
        _desktop_dist_exists=lambda directory: False,
        _installed_desktop_apps=lambda: [checkout / "Hermes.app"] if case == "target" else []))
    monkeypatch.setattr(update_proxy_env, "prefer_dotenv_proxy_env", lambda: None)
    monkeypatch.setattr(cmd, "git_operation_in_progress", lambda root: None)
    monkeypatch.setattr(gitlock, "release_dead_fetch_locks", lambda root: [])
    monkeypatch.setattr(gitlock, "release_dead_index_lock", lambda root: False)
    monkeypatch.setattr(cmd._check, "clear_git_debris", lambda root: None)
    monkeypatch.setattr(cmd, "_resolve_update_options", lambda *a: Namespace(gw_input_fn=None, assume_yes=True))
    monkeypatch.setattr(cmd, "_begin_update_receipt_and_plan", lambda args: object())
    monkeypatch.setattr(update_stage, "publish_stage", lambda *a: None)
    monkeypatch.setattr(cmd, "_pause_gateways_for_update", lambda *a: pytest.fail("second fleet stop"))
    monkeypatch.setattr(cmd, "_prepare_git_command", lambda **kw: pytest.fail("new checkout"))
    monkeypatch.setattr(archive, "capture", lambda: pytest.fail("re-baselined"))
    monkeypatch.setattr(cmd, "_source_completion_request",
                        lambda opts, plan, snapshot, token, desktop, gateway: {"plan": {}, "desktop": desktop})
    completed = []

    def complete(request):
        assert request["desktop"] == (case == "target")
        assert request["apply_mode"] == mode
        assert request["expected_sha"] == head
        assert cmd._commit.source_backup() == saved
        archive.verify_data(saved)
        completed.append(head)

    monkeypatch.setattr(cmd, "_complete_source_update", complete)
    if case in {"original", "target", "zip"}:
        cmd._cmd_update_impl(Namespace(), False)
        assert completed == [head]
    else:
        with pytest.raises(OSError, match="post_update_integrity" if case == "loss" else "verification incomplete"):
            cmd._cmd_update_impl(Namespace(), False)
        assert not completed
        assert pause.read()["token"]["unverified_backup"] == saved["id"]
        _assert_parked(["gateway", "run"])
        if case == "tampered":
            assert "Archive changed" in path.with_name("verification.txt").read_text()
    assert path.exists()


def test_ordinary_orphan_still_recovered(home, monkeypatch):
    from hermes_cli import update_pause_record as pause

    monkeypatch.setattr(pause, "_live_update_elsewhere", lambda: False)
    monkeypatch.setattr(pause, "identity_is_live", lambda ident: False)
    resumed = []
    monkeypatch.setattr(pause, "_resume_claimed", lambda path, body: resumed.append(body["token"]))
    pause.write({"pause_id": "normal", "resume_needed": True})
    pause.recover(["status"])
    assert resumed == [{"pause_id": "normal", "resume_needed": True}]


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
    path.write_text("model: {options: {limit: 7}}")
    saved = archive.capture()
    version = DEFAULT_CONFIG["_config_version"]
    path.write_text(f"_config_version: {version}\nmodel: {{options: {{limit: 7, added: 1}}}}\nadded: 1")
    archive.verify_data(saved)
    path.write_text(f"_config_version: {version}\nmodel: {{options: {{limit: 8}}}}")
    with pytest.raises(OSError, match="post_update_integrity"):
        archive.verify_data(saved)


@pytest.mark.parametrize("custom", [False, True])
@pytest.mark.parametrize("moved", [True, False])
def test_bundled_replacement_must_preserve_local_edits(home, monkeypatch, custom, moved):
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
    if moved:
        for path in (src, dest):
            (path.parent / "category").mkdir()
            path.rename(path.parent / "category" / "demo")
        src = src.parent / "category" / "demo"
        dest = dest.parent / "category" / "demo"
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
    plugin = profile / "plugin-update-checks" / "last-run"
    plugin.parent.mkdir()
    plugin.write_text("old")
    rotated = profile / "logs" / "gateway.log.1"
    rotated.write_text("old")
    launcher = profile / "gateway.cmd"
    launcher.write_text("old")
    cache = profile / "bootstrap-cache" / "install-live.sh"
    cache.parent.mkdir()
    cache.write_text("previous")
    script = home.parent / "scripts" / "install.sh"
    script.parent.mkdir()
    script.write_text("updated")
    saved = archive.capture()
    events = []
    token = {"platform": platform, "resume_needed": True, "unverified_backup": saved["id"]}
    monkeypatch.setattr("hermes_cli.update_pause_record.write", lambda token: None)

    def maintenance(root, *, after_dependencies, **kwargs):
        assert after_dependencies is None
        plugin.write_text("new")
        rotated.unlink()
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
            assert events == ["maintenance", "bootstrap", "launch-files"]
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
    def refresh_launchers():
        launcher.write_text("new")
        events.append("launch-files")

    refresh = main._refresh_bootstrap_cache_scripts

    def refresh_bootstrap(branch):
        refresh(branch)
        assert cache.read_text() == "updated"
        events.append("bootstrap")

    monkeypatch.setattr(main, "get_hermes_home", lambda: profile)
    monkeypatch.setattr(main, "_refresh_bootstrap_cache_scripts", refresh_bootstrap)
    monkeypatch.setattr(update_launch_files, "refresh_launch_files", refresh_launchers)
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
    assert cache.read_text() == ("previous" if loss else "updated")
    assert events == (["maintenance"] if loss else ["maintenance", "bootstrap", "launch-files", "restart"])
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


@pytest.mark.parametrize("case", ["before", "after", "wrong", "loss", "before_loss", "incomplete",
                                   "previous_missing", "previous_changed", "previous_dirty", "publishing_loss"])
def test_staged_retry_uses_original_evidence(home, monkeypatch, case):
    from gateway import status
    from hermes_cli import update_cmd_windows, update_lock, update_receipt

    root = home.parent / "active"
    root.mkdir()
    token = "1" * 32
    candidate = root.parent / f".active.candidate-{token}"
    if case.startswith("before"):
        candidate.mkdir()
    previous = root.parent / f".active.previous-{token}"
    if not candidate.exists() and case != "previous_missing":
        (previous / ".git").mkdir(parents=True)
    saved = archive.capture()
    data = {"schema": 1, "token": token, "root": str(root), "home": saved["home"],
            "sha": "a" * 40, "previous_sha": "b" * 40, "candidate": str(candidate),
            "unverified_backup": saved["id"], "recovery_digest": archive.save_recovery(saved, root, "a" * 40),
            "installed": not candidate.exists() and case != "incomplete"}
    if case == "publishing_loss":
        data.pop("installed")
        data["cutover"] = "swapping"
    marker = staged.pending_path(root)
    marker.write_text(json.dumps(data))
    events = []
    monkeypatch.setattr(staged, "_refuse_elevated", lambda: None)
    monkeypatch.setattr(staged, "_require_owner", lambda root: None)
    monkeypatch.setattr(staged, "_clean", lambda root: None)
    monkeypatch.setattr(staged, "_validate", lambda *a: None)

    def git(tree, verb, *args):
        if tree == previous:
            if verb == "status":
                return " M local.py" if case == "previous_dirty" else ""
            return "c" * 40 if case == "previous_changed" else data["previous_sha"]
        return "c" * 40 if case == "wrong" else data["sha"]

    monkeypatch.setattr(staged, "_git", git)
    monkeypatch.setattr(staged, "candidate_python", lambda root: "synthetic")
    monkeypatch.setattr(staged, "clean_env", lambda: {})
    monkeypatch.setattr(staged, "recover_gateway", lambda *a, **kw: pytest.fail("unverified recovery"))
    monkeypatch.setattr(staged, "os", Namespace(chdir=lambda directory: None))
    monkeypatch.setattr(staged, "rename_with_retry", lambda *a: events.append("rename"))
    monkeypatch.setattr(staged, "probe", lambda *a: None)
    monkeypatch.setattr(staged, "run_complete_install", lambda *a: events.append("publish"))
    monkeypatch.setattr(status, "get_running_pid", lambda: None)
    monkeypatch.setattr(update_cmd_windows, "_detect_venv_python_processes", lambda **kw: [])
    monkeypatch.setattr(update_lock, "UpdateLock", lambda: Namespace(acquire=lambda: True, release=lambda: None))
    monkeypatch.setattr(update_receipt, "begin_update_receipt", lambda: None)
    monkeypatch.setattr(update_receipt, "finalize_update_receipt", events.append)
    monkeypatch.setattr(archive, "capture", lambda: pytest.fail("re-baselined"))
    if case.endswith("loss"):
        (home / "auth.json").unlink()

    def run(command, **kwargs):
        if "input" in kwargs:
            assert marker.exists() and json.loads(kwargs["input"]) == saved
            events.append("verify")
            archive.verify_data(saved)
        else:
            assert not marker.exists()
            events.append("launch" if "-m" in command else "identity")

    monkeypatch.setattr(staged, "subprocess", Namespace(run=run))
    args = Namespace(stage=None, activate_stage=token)
    if case in {"before", "after"}:
        staged.run_stage_command(args, root)
        expected = ["rename", "rename", "publish"] if case == "before" else []
        assert events == [*expected, "verify", "launch", "identity", "success"]
    else:
        with pytest.raises((OSError, ValueError), match="verification incomplete|post_update_integrity|Retained previous"):
            staged.run_stage_command(args, root)
        expected = {"loss": ["verify"], "publishing_loss": ["publish", "verify"]}
        assert events == [*expected.get(case, []), "failed"]
        assert marker.exists()
        from hermes_cli import update_pause_record as pause
        monkeypatch.setattr(pause, "install_root", lambda: root)
        _assert_parked(["gateway", "run"])
    assert _zip(home, saved).exists()


@pytest.mark.parametrize("owner_live", [True, False])
def test_gateway_boot_honors_active_and_orphan_holds(home, monkeypatch, owner_live):
    from hermes_cli import update_pause_record as pause
    from hermes_cli._parser import command_argv

    root = home.parent / "checkout"
    root.mkdir()
    monkeypatch.setattr(pause, "install_root", lambda: root)
    monkeypatch.setattr(pause, "identity_is_live", lambda ident: owner_live)
    command = command_argv(["--profile", "other", "gateway", "run", "--quiet"])
    pause.guard_gateway_start(command)
    token = {"pause_id": "test", "unverified_backup": "held"}
    pause.write(token)
    for args in (None, command, ["gateway"], ["gateway", "-p", "other", "run"], ["gateway", "start"]):
        _assert_parked(args, "busy" if owner_live else "verification.txt")
    pause.guard_gateway_start(["gateway", "status"])
    assert pause.read()["token"] == token
    pause.discharge(token)
    pause.guard_gateway_start(command)
    pause.guard_gateway_start()


def test_gateway_guard_handles_parser_flags_and_private_failures(home, monkeypatch):
    from hermes_cli import update_pause_record as pause
    from hermes_cli.subcommands.gateway import build_gateway_parser

    parser = ArgumentParser()
    build_gateway_parser(parser.add_subparsers(), cmd_gateway=None, cmd_proxy=None, cmd_gateway_enroll=None)
    root = home.parent / "checkout"
    root.mkdir()
    monkeypatch.setattr(pause, "install_root", lambda: root)
    pause.record_path().write_text("broken")
    for tail in ([], ["run"], ["run", "--quiet"], ["start"], ["restart"]):
        command = ["gateway", "--accept-hooks", *tail]
        assert parser.parse_args(command).accept_hooks
        assert str(home) not in _assert_parked(command, "pause record")
    pause.guard_gateway_start(["gateway", "--accept-hooks", "status"])
    pause.guard_gateway_start(["gateway", "run", "--help"])
    pause.record_path().unlink()
    staged.pending_path(root).write_text("broken")
    _assert_parked(reason="activation marker")


@pytest.mark.platforms("windows")
def test_retired_launcher_cleanup_preserves_backup(home):
    from hermes_cli._launchers import _collect_retired

    directory = home / "bin"
    directory.mkdir()
    launchers = [directory / "hermes.exe", directory / "hermes-acp.exe"]
    retired = [exe.with_name(exe.name + suffix) for exe in launchers
               for suffix in (".deleteme", ".123.deleteme")]
    for path in retired:
        path.write_bytes(b"old launcher")
    saved = archive.capture()
    target = "a" * 40
    record = {"unverified_backup": saved["id"],
              "recovery_digest": archive.save_recovery(saved, home.parent, target)}
    for exe in launchers:
        _collect_retired(exe)
    with ZipFile(_zip(home, saved)) as zf:
        for path in retired:
            assert not path.exists()
            assert zf.read(f"bin/{path.name}") == b"old launcher"
    with pytest.raises(OSError, match="post_update_integrity"):
        archive.load_recovery(record, home.parent, target, untouched=True)
    archive.verify_data(saved)


@pytest.mark.platforms("windows")
def test_retired_launcher_replacements_allow_only_generated_names(home):
    names = ("bin/hermes.exe.bad.deleteme", "bin/hermes-acp.cmd.deleteme",
             "bin/nested/hermes.exe.deleteme", "profiles/other/bin/hermes.exe.deleteme",
             "bin/other.exe.123.deleteme", "bin/user.txt")
    retired = [home / "bin/hermes.exe.deleteme", home / "bin/hermes.exe.123.deleteme"]
    for path in [home / name for name in names] + retired:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"original")
    saved = archive.capture()
    for name in names:
        (home / name).unlink()
        with pytest.raises(OSError, match="post_update_integrity"):
            archive.verify_data(saved)
        (home / name).write_bytes(b"original")
    for path in retired:
        path.write_bytes(b"newly retired launcher")
    archive.verify_data(saved)
    with ZipFile(_zip(home, saved)) as zf:
        for path in retired:
            assert zf.read(f"bin/{path.name}") == b"original"


@pytest.mark.platforms("windows")
def test_user_bin_accepts_only_owned_replacements(home, monkeypatch):
    from hermes_cli import _launchers

    checkout = home.parent / "checkout"
    checkout.mkdir()
    directory = home / "bin"
    directory.mkdir()
    monkeypatch.setattr(_launchers, "_load_script_maker", lambda: None)
    monkeypatch.setattr(_launchers, "_store_script_maker", lambda python: None)

    def publish(root, runtime):
        return _launchers.mint_launcher("hermes", root, directory, root / runtime / "python.exe", None)

    launcher = publish(checkout, "old")
    other = directory / "user.exe"
    other.write_bytes(b"user file")
    saved = archive.capture(checkout=checkout)
    with ZipFile(_zip(home, saved)) as zf:
        original = zf.read("bin/hermes.cmd")
    publish(checkout, "new")
    assert launcher.read_bytes() != original
    archive.verify_data(saved)
    publish(home.parent / "another", "new")
    with pytest.raises(OSError, match="post_update_integrity"):
        archive.verify_data(saved)
    publish(checkout, "new")
    other.unlink()
    with pytest.raises(OSError, match="post_update_integrity"):
        archive.verify_data(saved)


@pytest.mark.parametrize("failure", ["rename", "publish", "resync", "interrupted", "promoted"])
def test_staged_rollback_releases_hold_only_after_restoration(home, monkeypatch, failure):
    from gateway import status
    from hermes_cli import update_cmd_windows, update_lock, update_pause_record as pause, update_receipt

    root = home.parent / "active"
    root.mkdir()
    token = "2" * 32
    (root / ".git").mkdir()
    candidate = root.parent / f".active.candidate-{token}"
    candidate.mkdir()
    (root / "generation").write_text("old")
    (candidate / "generation").write_text("new")
    marker = staged.pending_path(root)
    marker.write_text(json.dumps({"schema": 1, "root": str(root), "token": token,
                                  "candidate": str(candidate), "home": str(home / "profiles" / "other"),
                                  "sha": "a" * 40, "previous_sha": "b" * 40}))
    monkeypatch.setattr(pause, "install_root", lambda: root)
    monkeypatch.setattr(staged, "_refuse_elevated", lambda: None)
    monkeypatch.setattr(staged, "_require_owner", lambda root: None)
    monkeypatch.setattr(staged, "candidate_python", lambda root: "synthetic")
    monkeypatch.setattr(staged, "clean_env", lambda: {})
    monkeypatch.setattr(staged, "probe", lambda root: None)
    monkeypatch.setattr(staged, "os", Namespace(chdir=lambda directory: None))
    monkeypatch.setattr(status, "get_running_pid", lambda: None)
    monkeypatch.setattr(update_cmd_windows, "_detect_venv_python_processes", lambda **kw: [])
    monkeypatch.setattr(update_lock, "UpdateLock", lambda: Namespace(acquire=lambda: True, release=lambda: None))
    monkeypatch.setattr(update_receipt, "begin_update_receipt", lambda: None)
    monkeypatch.setattr(update_receipt, "finalize_update_receipt", lambda outcome: None)
    events = []

    def validate(root, data):
        assert (root / "generation").read_text() == "old"
        assert (candidate / "generation").read_text() == "new"

    def rename(src, dst):
        if failure == "rename" and src == candidate:
            raise OSError("promotion failed")
        src.rename(dst)
        if (failure == "interrupted" and src == root) or (failure == "promoted" and src == candidate):
            raise KeyboardInterrupt

    def publish(*args):
        if failure == "publish":
            raise OSError("publication failed")
        if failure == "resync":
            raise staged.subprocess.CalledProcessError(staged.SYNC_COMMITTED_EXIT, str(candidate))

    def resync(*args):
        raise OSError(str(candidate))

    def recover(root, **kwargs):
        pending = staged.load_pending(root, token)
        assert not {"unverified_backup", "recovery_digest"} & pending.keys()
        pause.guard_gateway_start(["gateway", "run"])
        events.append("old")

    def run(command, **kwargs):
        if "input" in kwargs:
            _assert_parked(["gateway", "run"])
            saved = json.loads(kwargs["input"])
            with ZipFile(_zip(home, saved)) as zf:
                assert zf.read("auth.json") == (home / "auth.json").read_bytes()
            archive.verify_data(saved)
            events.append("verified")
        elif "-m" in command:
            pause.guard_gateway_start(["gateway", "run"])
            events.append("new")

    monkeypatch.setattr(staged, "_validate", validate)
    monkeypatch.setattr(staged, "rename_with_retry", rename)
    monkeypatch.setattr(staged, "run_complete_install", publish)
    monkeypatch.setattr(staged, "run_resync_previous", resync)
    monkeypatch.setattr(staged, "recover_gateway", recover)
    monkeypatch.setattr(staged, "subprocess", Namespace(run=run, CalledProcessError=staged.subprocess.CalledProcessError))
    args = Namespace(stage=None, activate_stage=token)
    if failure in {"interrupted", "promoted"}:
        if failure == "promoted":
            from hermes_cli import _launchers
            monkeypatch.setattr(_launchers, "_load_script_maker", lambda: None)
            monkeypatch.setattr(_launchers, "_store_script_maker", lambda python: None)
            (home / "bin").mkdir()
            _launchers.mint_launcher("hermes", root, home / "bin", root / "old" / "python.exe", None)
        with pytest.raises(KeyboardInterrupt):
            staged.run_stage_command(args, root)
        promoted = failure == "promoted"
        assert root.exists() == promoted and not events
        _assert_parked()
        first, = home.parent.glob(".hermes-update-backups/*/home.zip")
        before = first.read_bytes()
        monkeypatch.setattr(staged, "candidate_python", lambda tree: tree / "python.exe")
        command = staged.activation_command(root, staged.load_pending(root, token))
        assert Path(command[0]).parent == (root if promoted else candidate)
        monkeypatch.setattr(staged, "_git", lambda tree, verb, *args:
                            ("a" if tree == root else "b") * 40 if verb == "rev-parse" else "")
        monkeypatch.setattr(archive, "capture", lambda **kw: pytest.fail("re-baselined"))
        if promoted:
            # Publication rewrote an owned launcher before the marker was committed.
            _launchers.mint_launcher("hermes", root, home / "bin", root / "new" / "python.exe", None)
            monkeypatch.setattr(staged, "rename_with_retry", lambda *a: pytest.fail("repeated swap"))
            failure = "publish"
            with pytest.raises(OSError, match="publication failed"):
                staged.run_stage_command(args, root)
            assert not events and not staged.load_pending(root, token).get("installed")
            _assert_parked()
        failure = None
        monkeypatch.setattr(staged, "run_complete_install", lambda *a: events.append("published"))
        staged.run_stage_command(args, root)
        assert events == ["published", "verified", "new"]
        assert (root / "generation").read_text() == "new"
        assert (root.parent / f".active.previous-{token}" / "generation").read_text() == "old"
        assert first.read_bytes() == before
        return
    if failure == "resync":
        steps = []
        monkeypatch.setattr(update_receipt, "record_step", lambda *args: steps.append(args))
        with pytest.raises(RuntimeError, match="--activate-stage") as error:
            staged.run_stage_command(args, root)
        assert ("pm_state_restore", False, str(error.value)) in steps
        assert str(candidate) not in str(steps) and "hermes update" not in str(error.value)
        assert not events and staged.load_pending(root, token)["unverified_backup"]
        _assert_parked()
        return
    with pytest.raises(OSError, match="failed"):
        staged.run_stage_command(args, root)
    assert events == ["old"]
    first, = home.parent.glob(".hermes-update-backups/*/home.zip")
    before = first.read_bytes()
    (home / "auth.json").write_text("new data")
    failure = None
    staged.run_stage_command(args, root)
    assert events == ["old", "verified", "new"]
    assert len(list(home.parent.glob(".hermes-update-backups/*/home.zip"))) == 2
    assert first.read_bytes() == before


def test_session_uid_backfill_preserves_ids_and_content(home):
    from hermes_state import SessionDB

    db = home / "profiles" / "other" / "state.db"
    db.unlink()
    SessionDB(db_path=db).close()
    _execute(db, """
        INSERT INTO sessions(id,source,started_at) VALUES('s','cli',1);
        INSERT INTO messages(id,session_id,role,content,timestamp) VALUES
            (1,'s','user','original',1),(2,'s','assistant','response',2);
        UPDATE messages SET message_uid=NULL WHERE id=1;
        DELETE FROM state_meta WHERE key='message_uid_backfill';
        INSERT INTO state_meta(key,value) VALUES ('message_uid_backfill_id','0');
    """)
    saved = archive.capture()
    archive.verify_data(saved)
    with closing(connect_tracked(db)) as conn:
        uid, = conn.execute("SELECT message_uid FROM messages WHERE id=1").fetchone()
        assert len(uid) == 32 and uid == bytes.fromhex(uid).hex()
        assert conn.execute("SELECT key FROM state_meta WHERE key LIKE 'message_uid_backfill%'").fetchall() == [
            ("message_uid_backfill",)]
    _execute(db, "UPDATE messages SET message_uid='Z' WHERE id=1;")
    with pytest.raises(OSError, match="post_update_integrity"):
        archive.verify_data(saved)
    _execute(db, f"UPDATE messages SET message_uid='{uid}',content='changed' WHERE id=1;")
    with pytest.raises(OSError, match="post_update_integrity"):
        archive.verify_data(saved)
    _execute(db, "UPDATE messages SET content='original' WHERE id=1; UPDATE messages SET message_uid=lower(hex(randomblob(16))) WHERE id=2;")
    with pytest.raises(OSError, match="post_update_integrity"):
        archive.verify_data(saved)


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
    from hermes_cli import update_cmd as cmd, update_cmd_zip as fallback
    monkeypatch.setattr(cmd, "_m", lambda: Namespace(PROJECT_ROOT=root, _resolve_update_branch=lambda args: "main"))
    monkeypatch.setattr(fallback, "_abort_zip_update_if_dirty_tree", lambda: None)
    monkeypatch.setattr(fallback, "_download_and_swap_zip", lambda *a: "a" * 40)

    def interrupt(request):
        assert version_info._stamp_version_info().commit == request["expected_sha"]
        raise InterruptedError("dependency failure")

    monkeypatch.setattr(cmd, "_complete_source_update", interrupt)
    with pytest.raises(InterruptedError):
        fallback._update_via_zip(Namespace(), completion_request={})
    assert version_info._stamp_version_info().commit == "a" * 40

    from hermes_cli import _subprocess_compat, source_build, source_completion, update_cmd_maint, venv_sync
    monkeypatch.setattr(_subprocess_compat, "expose_pm_git", lambda root: None)
    monkeypatch.setattr(source_build, "build_update_products", lambda *a, **kw: None)
    monkeypatch.setattr(venv_sync, "publish_launchers", lambda root: None)
    monkeypatch.setattr(update_cmd_maint, "_run_post_update_maintenance", lambda **kwargs: True)
    assert source_completion._complete_locked(
        root, desktop=False, assume_yes=True, gateway_mode=False, pre_update_snapshot_id=None,
        pre_update_version=None, completion_message=None, announce=None, archive_commit="a" * 40)
    assert version_info._stamp_version_info().commit == "a" * 40


def test_nested_migration_recognizes_only_the_old_default(home):
    from hermes_cli.config_defaults import DEFAULT_CONFIG

    path = home / "profiles" / "other" / "config.yaml"
    path.write_text("_config_version: 52\nagent: {clarify_timeout: 3600, custom: 7}")
    saved = archive.capture()
    header = f"_config_version: {DEFAULT_CONFIG['_config_version']}\n"
    path.write_text(header + "agent: {clarify_timeout: 90, custom: 7}")
    archive.verify_data(saved)
    path.write_text(header + "agent: {clarify_timeout: 90, custom: 8}")
    with pytest.raises(OSError, match="post_update_integrity"):
        archive.verify_data(saved)
    assert path.read_text() == header + "agent: {clarify_timeout: 90, custom: 8}"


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
