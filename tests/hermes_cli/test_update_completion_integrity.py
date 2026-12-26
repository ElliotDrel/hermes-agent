"""Source update identity, restart boundaries and interrupted-run evidence."""

from contextlib import nullcontext
from contextvars import ContextVar
import json
from pathlib import Path
import sqlite3
import sys
from types import SimpleNamespace

import pytest

from hermes_cli import update_cmd, update_completion, update_receipt


@pytest.fixture(autouse=True)
def isolated_receipt(tmp_path, monkeypatch):
    monkeypatch.setattr(update_receipt, "_current", ContextVar("test_run", default=None))
    monkeypatch.setattr(update_receipt, "_receipt_dir", lambda: tmp_path / "receipts")
    monkeypatch.setattr(update_receipt, "_receipt_dirs", lambda: [tmp_path / "receipts"])


def test_zip_identity_remains_mutable_with_stale_git(tmp_path, monkeypatch):
    from hermes_cli import source_check, source_stamp, update_contract, version_info

    (tmp_path / ".git").mkdir()
    monkeypatch.setattr(version_info, "_resolve_stamp_file", lambda: tmp_path / "install-stamp.json")
    monkeypatch.setattr(version_info, "_run_git", lambda *args: "b" * 40)
    stamp = source_stamp.write_source_stamp(tmp_path, archive_commit="a" * 40)
    assert not update_contract.is_commit_build(tmp_path)
    assert source_check._unsupported_reason(stamp, tmp_path, explicit_root=True, embedded=None) is None
    assert version_info.installed_commit_sha() == "a" * 40
    assert version_info._stamp_version_info().source == "zip"
    assert source_check._unsupported_reason(
        dict(stamp, source="commit-build"), tmp_path, explicit_root=True, embedded=None)["reason"] == "commit-build"


def test_empty_archive_commit_never_reads_git(tmp_path, monkeypatch, capsys):
    from hermes_cli import _subprocess_compat, source_build, source_completion, source_stamp, update_cmd_maint, venv_sync

    monkeypatch.setattr(_subprocess_compat, "expose_pm_git", lambda root: None)
    monkeypatch.setattr(source_build, "build_update_products", lambda *a, **kw: None)
    monkeypatch.setattr(venv_sync, "publish_launchers", lambda root: None)
    monkeypatch.setattr(update_cmd_maint, "_run_post_update_maintenance", lambda **kw: True)
    monkeypatch.setattr(source_stamp, "_git_version_info", lambda *a, **kw: pytest.fail("stale Git fallback"))
    source_completion._complete_locked(
        tmp_path, desktop=False, assume_yes=True, gateway_mode=False, pre_update_snapshot_id=None,
        pre_update_version=None, completion_message=None, announce=None, archive_commit="")
    assert "Missing ZIP commit identity" in capsys.readouterr().err
    assert not (tmp_path / "install-stamp.json").exists()


@pytest.mark.parametrize("case", ["deferred", "resumed", "normal", "data_loss"])
def test_identity_check_follows_actual_restart(tmp_path, monkeypatch, case):
    from hermes_cli.update_protection import archive
    from pm import receipt

    checked, resumed = [], []
    rows = [{"pid": 7, "kind": "gateway", "profile": "default"},
            {"pid": 8, "kind": "gateway", "profile": "sibling"}]
    token = {"resume_needed": True, "identities": {"7": 100}} if case == "resumed" else {}
    request = dict(receipt={"update_id": "test", "steps": []}, backup={"id": "original"},
                   no_gateway_restart=case != "normal", windows_resume=token, gateway_mode=False,
                   plan={"runtimes": rows}, expected_sha="a" * 40)

    def complete(req):
        req["data_verified"] = case != "data_loss"
        return True

    monkeypatch.setattr(receipt, "accept_worker_receipt", lambda *args: None)
    monkeypatch.setattr(update_completion, "_complete_selected", complete)
    monkeypatch.setattr(update_completion, "_read_terminal_receipt", lambda req: {"outcome": "success"})
    monkeypatch.setattr(update_receipt, "finalize_pending_update_receipt", lambda *args: None)
    monkeypatch.setattr(update_cmd, "_resume_windows_gateways_after_update", resumed.append)
    monkeypatch.setattr(archive, "verify_gateways", lambda sha, fleet: checked.extend(fleet))
    result = tmp_path / "result.json"
    assert update_completion._finish(request, result) == int(case == "data_loss")
    assert checked == {"normal": rows, "resumed": rows[:1]}.get(case, [])
    assert resumed == ([] if case == "data_loss" else [token])
    assert json.loads(result.read_text())["verified_backup"] == (None if case == "data_loss" else "original")


def test_deferred_fleet_is_durable_before_finalization(monkeypatch):
    from hermes_cli import update_cmd_fleet, update_cmd_fleet_verify as fleet, update_cmd_maint

    snapshot = [{"profile": "default", "state": "current", "pid": 7}]
    update_completion._resume_receipt({"update_id": "saved", "outcome": "running", "pid": 7})
    update_receipt.persist_running_receipt()
    monkeypatch.setattr(fleet, "_print_legacy_units_warning", lambda: None)
    monkeypatch.setattr(fleet, "_collect_fleet_snapshot", lambda *args: snapshot)
    monkeypatch.setattr(fleet, "_named_gateways_still_owed", lambda: False)
    monkeypatch.setattr(update_cmd_maint, "_refresh_dashboard_after_update", lambda **kw: set())
    monkeypatch.setattr(update_cmd_fleet, "_clear_fleet_restart_pending_marker", lambda: None)
    monkeypatch.setattr(update_cmd, "_surviving_pre_update_serve_runtimes", lambda plan: [])
    monkeypatch.setattr(update_cmd, "_m", lambda: SimpleNamespace(_fleet_probe_expected_runtimes=lambda *a: True))
    monkeypatch.setattr(update_receipt, "print_fleet_version_matrix", lambda rows: False)
    restart = SimpleNamespace(incomplete=False, restarted_services=[], failed_or_stale_units=[],
                              pre_restart_gateway_pids=None, fleet_probe_signals=lambda: ([], []))
    fleet._verify_fleet_after_update(restart, _pre_update_plan=None, _windows_gateway_resume=None,
                                     update_complete=False, defer_receipt=True)
    _, record = update_receipt.read_run_record("saved")
    assert record["outcome"] == "running" and record["fleet"] == snapshot


def test_interrupted_source_retry_keeps_installed_desktop(tmp_path, monkeypatch):
    from hermes_cli import gitlock, update_proxy_env, update_stage

    app = SimpleNamespace(PROJECT_ROOT=tmp_path, _resolve_update_branch=lambda args: "main",
                          _desktop_packaged_executable=lambda path: None, _desktop_dist_exists=lambda path: False,
                          _installed_desktop_apps=lambda: ["installed"])
    monkeypatch.setattr(update_cmd, "_m", lambda: app)
    monkeypatch.setattr(update_proxy_env, "prefer_dotenv_proxy_env", lambda: None)
    monkeypatch.setattr(update_cmd, "git_operation_in_progress", lambda root: None)
    monkeypatch.setattr(gitlock, "release_dead_fetch_locks", lambda root: [])
    monkeypatch.setattr(gitlock, "release_dead_index_lock", lambda root: False)
    monkeypatch.setattr(update_cmd._check, "clear_git_debris", lambda root: None)
    opts = SimpleNamespace(gw_input_fn=None, assume_yes=True, pre_update_version=None)
    monkeypatch.setattr(update_cmd, "_resolve_update_options", lambda *a: opts)
    plan = SimpleNamespace(to_dict=lambda: {"runtimes": []})
    monkeypatch.setattr(update_cmd, "_begin_update_receipt_and_plan", lambda args: plan)
    monkeypatch.setattr(update_stage, "publish_stage", lambda *args: None)
    update_completion._resume_receipt({"update_id": "retry"})
    saved = dict(backup={"id": "original"}, mode="git", target="a" * 40, runtimes=[])
    monkeypatch.setattr(update_cmd._commit, "resume_interrupted", lambda root: ({}, saved))
    monkeypatch.setattr(update_cmd, "_complete_source_update", lambda request: request)
    request = update_cmd._cmd_update_impl(SimpleNamespace(), False)
    assert request["desktop"] is True and request["expected_sha"] == saved["target"]


def test_no_snapshot_id_leaves_sibling_loss_for_verification(tmp_path, monkeypatch):
    from hermes_cli import backup, config, update_cmd_config

    root = tmp_path / ".hermes"
    jobs = root / "profiles" / "sibling" / "cron" / "jobs.json"
    jobs.parent.mkdir(parents=True)
    jobs.write_text('{"jobs": [{"id": "nightly", "prompt": "report"}]}')
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    monkeypatch.setenv("HERMES_HOME", str(root))
    snapshots = backup.create_pre_update_snapshots_all_profiles(root)
    assert snapshots["sibling"]
    monkeypatch.setattr(update_cmd_config, "_LAST_SIBLING_SNAPSHOTS", snapshots)
    monkeypatch.setattr(config, "get_missing_env_vars", lambda **kw: [])
    monkeypatch.setattr(config, "get_missing_config_fields", lambda: [])
    monkeypatch.setattr(config, "check_config_version", lambda **kw: (1, 1))
    monkeypatch.setattr(update_cmd, "_migrate_sibling_profile_configs", lambda *a: [])
    jobs.write_text('{"jobs": []}')
    update_cmd_config._check_and_apply_config_migration(pre_update_snapshot_id=None)
    assert json.loads(jobs.read_text()) == {"jobs": []}


@pytest.mark.parametrize("fault", ["held", "marker", "corrupt", "healthy"])
def test_historical_takeover_checks_data_before_restart(tmp_path, monkeypatch, fault):
    from hermes_cli import (main, source_build, source_stamp, update_cmd_windows, update_finish,
                            update_launch_files, update_lock, update_pause_record, venv_sync)
    from pm import receipt

    calls = []
    db = tmp_path / "state.db"
    if fault == "corrupt":
        db.write_bytes(b"broken")
    else:
        with sqlite3.connect(db) as conn:
            conn.execute("CREATE TABLE sample(value)")
        conn.close()
    context, result = tmp_path / "context.json", tmp_path / "result.json"
    token = {"resume_needed": True}
    if fault == "held":
        token["unverified_backup"] = "original"
    context.write_text(json.dumps(dict(root=str(tmp_path), update_id="old", gateway_mode=False,
                                      windows_resume=token, desktop=False, assume_yes=True)))
    monkeypatch.setattr(sys, "path", sys.path.copy())
    monkeypatch.setattr(sys, "argv", [])
    monkeypatch.setitem(sys.modules, "hermes_bootstrap", SimpleNamespace())
    monkeypatch.setattr(main, "PROJECT_ROOT", tmp_path)
    monkeypatch.setattr(update_lock, "UpdateLock", lambda **kw: nullcontext(SimpleNamespace(acquired=True)))
    monkeypatch.setattr(update_receipt, "begin_update_receipt", lambda **kw: update_completion._resume_receipt(
        {"update_id": "old", "outcome": "running", "steps": []}))
    monkeypatch.setattr(update_receipt, "finalize_pending_update_receipt", lambda *args: result)
    monkeypatch.setattr(update_receipt, "_profile_homes", lambda: [("sibling", tmp_path)])
    monkeypatch.setattr(update_pause_record, "_mutex", lambda **kw: nullcontext())
    monkeypatch.setattr(update_pause_record, "pending_verification", lambda: fault == "marker")
    monkeypatch.setattr(update_pause_record, "install_root", lambda: tmp_path)
    monkeypatch.setattr(receipt, "accept_worker_receipt", lambda *args: None)
    monkeypatch.setattr(venv_sync, "arm_completion", lambda root: None)
    monkeypatch.setattr(venv_sync, "clear_completion", lambda root: None)
    monkeypatch.setattr(source_build, "build_update_products", lambda *a, **kw: None)
    monkeypatch.setattr(source_stamp, "write_source_stamp", lambda root: None)
    monkeypatch.setattr(update_cmd, "_run_post_update_maintenance", lambda **kw: True)
    monkeypatch.setattr(update_launch_files, "refresh_launch_files", lambda: calls.append("publish"))
    monkeypatch.setattr(update_cmd, "_restart_gateway_fleet_after_update", lambda *a: calls.append("restart"))
    monkeypatch.setattr(update_cmd, "_resume_windows_gateways_and_merge_outcome", lambda *a: calls.append("merge"))
    monkeypatch.setattr(update_cmd, "_verify_fleet_after_update", lambda *a, **kw: None)
    monkeypatch.setattr(update_cmd_windows, "_resume_windows_gateways_after_update", lambda t: calls.append("resume") or t.clear())
    code = update_finish.main(context, result)
    assert bool(code) is (fault != "healthy")
    assert calls == (["publish", "restart", "merge", "resume"] if fault == "healthy" else [])
    assert json.loads(result.read_text())["resume_handled"]
    if fault == "corrupt":
        assert db.read_bytes() == b"broken"
