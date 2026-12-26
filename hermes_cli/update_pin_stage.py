"""Pinned, inert preparation and explicit Windows detached-gateway activation (HERMES-FORK-028).

Candidates and retained previous installations are siblings of the install. No
live source, dependency, configuration or gateway is changed during preparation.
Not ``update_stage`` (upstream's desktop progress helper): never shadow that name.
"""
from __future__ import annotations

import json
import os
from os.path import lexists
from pathlib import Path
import re
import subprocess
import sys
import time
from uuid import uuid4

from hermes_cli.update_pin_stage_env import (
    SYNC_COMMITTED_EXIT, build_candidate_environment, candidate_python, clean_env, probe,
    rename_with_retry, run_complete_install, run_resync_previous,
)
from hermes_cli.update_pin_stage_recovery import (
    GATEWAY_EXIT_WAIT_S, GatewayStillRunning, consume_marker, recover_gateway,
)
from hermes_constants import get_hermes_home
from hermes_platform.host import is_elevated as _is_elevated

MODULE = "hermes_cli.update_pin_stage"


class ElevatedSession(ValueError):
    """Staging/activation refused because this process holds an administrator token."""


def _refuse_elevated() -> None:
    """Fail closed from an elevated process: everything it writes is owned by the Administrators group."""
    if _is_elevated():
        raise ElevatedSession(
            "Refusing to stage or activate from an elevated (administrator-token) process: run from a "
            "normal, non-elevated terminal. Elevated sessions (including Windows OpenSSH for admin "
            "accounts) create files your normal account cannot open, and a gateway launched from one "
            "runs elevated too.")


def pending_path(root: Path) -> Path:
    return root.parent / f".{root.name}.pin-stage.json"


def _legacy_pending_path(root: Path) -> Path:
    # The pre-v0.23.2 fork wrote this name; its loaded /restart handler would run
    # ``-m hermes_cli.update_stage`` (upstream's helper has no entrypoint) and strand
    # the gateway, so new markers never use it. Old-staged pins are still activatable.
    return root.parent / f".{root.name}.staged-update.json"


def _marker(root: Path) -> Path:
    return next((path for path in (pending_path(root), _legacy_pending_path(root)) if path.exists()),
                pending_path(root))


def _git(root: Path, *args: str) -> str:
    result = subprocess.run(["git", *args], cwd=root, capture_output=True, text=True,
                            encoding="utf-8", errors="replace", check=True, timeout=300, env=clean_env())
    return result.stdout.strip()


def _clean(root: Path) -> None:
    if _git(root, "status", "--porcelain", "--untracked-files=all"):
        raise ValueError(f"Staging/activation requires a clean checkout: {root}")


def _require_owner(root: Path) -> None:
    if sys.platform != "win32":
        raise ValueError("Staged activation currently supports native Windows detached gateways only.")
    from hermes_cli.config import is_managed
    if is_managed():
        raise ValueError("Managed installations must use their package manager.")
    if not (root / ".git").is_dir():
        raise ValueError("Staging requires a standalone Git clone, not a linked worktree.")
    # Do not silently leave services, another profile or Desktop on an old generation.
    from hermes_cli.update_cmd_windows import _desktop_owns_gateway_lifecycle
    from gateway.restart import is_container_restart_context, is_gateway_supervisor_process
    from gateway.status import get_running_pid, read_runtime_status
    status = read_runtime_status() or {}
    if (is_gateway_supervisor_process() or is_container_restart_context()
            or _desktop_owns_gateway_lifecycle(project_root=root)):
        raise ValueError("Staging supports a detached gateway only; service/Desktop owners are unsupported.")
    from hermes_cli.gateway_supervised_restart import gateway_declares_external_supervisor
    from hermes_cli.profiles import profiles_to_serve
    pid = get_running_pid()
    if pid and gateway_declares_external_supervisor(pid):
        raise ValueError("Externally supervised gateways cannot use staged detached activation.")
    homes = status.get("served_profiles") or []
    if len(homes) > 1 or len(profiles_to_serve(multiplex=True)) > 1:
        raise ValueError("Staging does not activate multi-profile fleets.")


def _carry_remotes(root: Path, candidate: Path) -> None:
    """Re-declare the installed tree's other remotes (e.g. ``upstream``) in the candidate; read-only on root."""
    for name in _git(root, "remote").split():
        if name == "origin":
            continue
        url = _git(root, "remote", "get-url", name)
        _git(candidate, "remote", "add", name, url)
        push = _git(root, "remote", "get-url", "--push", name)
        if push != url:
            _git(candidate, "remote", "set-url", "--push", name, push)


def stage(root: Path, sha: str, branch: str = "live") -> dict:
    _refuse_elevated()
    root = root.resolve()
    if not re.fullmatch(r"[0-9a-f]{40}", sha):
        raise ValueError("--stage requires the exact lowercase 40-character published commit SHA.")
    if not branch or branch.startswith("-"):
        raise ValueError("Invalid published branch.")
    _require_owner(root)
    _clean(root)
    if pending_path(root).exists() or _legacy_pending_path(root).exists():
        raise ValueError("A candidate is already staged; activate it or explicitly move its pending marker aside.")
    token = uuid4().hex
    candidate = root.parent / f".{root.name}.candidate-{token}"
    origin = _git(root, "remote", "get-url", "origin")
    # Fetch in the candidate only. The installed repo's HEAD, index, refs and venv stay untouched.
    subprocess.run(["git", "clone", "--no-checkout", "--single-branch", "--branch", branch,
                    "--", origin, str(candidate)], check=True, env=clean_env(), timeout=600)
    _carry_remotes(root, candidate)
    tip = _git(candidate, "rev-parse", f"refs/remotes/origin/{branch}")
    # Exact pin must be published on this branch; later branch movement is harmless.
    _git(candidate, "merge-base", "--is-ancestor", sha, tip)
    _git(candidate, "checkout", "-B", branch, sha)
    if not (candidate / "hermes_cli" / "update_pin_stage.py").is_file():
        raise ValueError("Published candidate predates staged activation support; publish a compatible candidate first.")
    from hermes_cli.update_pin_stage_features import active_features
    # What the active install runs (PM's record, or a pre-PM venv's dist-info) must survive the swap.
    features, features_source = active_features(root, candidate)
    build_candidate_environment(candidate, ["all", *features])
    probe(candidate)
    _clean(candidate)
    if _git(candidate, "rev-parse", "HEAD") != sha:
        raise ValueError("Candidate revision changed during preparation.")
    data = {"schema": 1, "token": token, "sha": sha, "branch": branch,
            "root": str(root), "candidate": str(candidate), "home": str(get_hermes_home().resolve()),
            "previous_sha": _git(root, "rev-parse", "HEAD"),
            "features": features, "features_source": features_source}
    from utils import atomic_json_write
    atomic_json_write(pending_path(root), data)
    return data


def _pending_data(root: Path) -> dict | None:
    path = _marker(root)
    if not path.exists():
        return None
    data = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict) or not all(isinstance(data.get(key), str) for key in
            ("token", "sha", "root", "candidate", "home", "previous_sha")):
        raise ValueError("Malformed staged candidate marker; gateway unchanged.")
    return data


def load_pending(root: Path, token: str | None = None) -> dict | None:
    data = _pending_data(root)
    if data is None:
        return None
    expected = root.parent / f".{root.name}.candidate-{data['token']}"
    if (data.get("schema") != 1 or data.get("root") != str(root.resolve())
            or data.get("candidate") != str(expected.resolve())
            or not re.fullmatch(r"[0-9a-f]{32}", data["token"])
            or not re.fullmatch(r"[0-9a-f]{40}", data["sha"])
            or data.get("home") != str(get_hermes_home().resolve())
            or (token is not None and token != data["token"])):
        raise ValueError("Staged candidate does not belong to this installation/profile/token.")
    return data


def _held_activation(root: Path) -> dict | None:
    from hermes_cli.update_pause_record import pending_verification
    from hermes_cli.update_protection.archive import RECOVERY_HELP

    if pending_verification():
        raise ValueError(f"{RECOVERY_HELP} Retry hermes update first.")
    data = load_pending(root)
    return data if data and "unverified_backup" in data else None


def _retained_checkout(root: Path, data: dict) -> Path:
    """Only the clean original clone can stand in for a missing root or back a rollback."""
    from hermes_dir_acl import is_reparse_point

    previous = root.parent / f".{root.name}.previous-{data['token']}"
    if (is_reparse_point(previous) or is_reparse_point(previous / ".git")
            or not (previous / ".git").is_dir()
            or _git(previous, "rev-parse", "HEAD") != data["previous_sha"]
            or _git(previous, "status", "--porcelain", "--untracked-files=all")):
        raise ValueError("Retained previous installation is missing or changed. Keep gateways stopped for review.")
    return previous


def _record_installation(root: Path, data: dict, previous: Path) -> None:
    from utils import atomic_json_write

    data.update(previous=str(previous), installed=True)
    data.pop("cutover", None)
    atomic_json_write(_marker(root), data, fsync_dir=True)


def _retry_activation(root: Path, data: dict, token: str) -> dict:
    from hermes_cli.update_protection.archive import load_recovery, RECOVERY_HELP

    _require_owner(root)
    _clean(root)
    publishing = data.get("cutover") == "swapping" and "installed" not in data
    if (token != data["token"] or lexists(data["candidate"])
            or (not publishing and data.get("installed") is not True)
            or _git(root, "rev-parse", "HEAD") != data["sha"]):
        raise ValueError(RECOVERY_HELP)
    previous = _retained_checkout(root, data)
    # Publication may already have replaced launchers. Verify the archive and idle
    # state now, then compare all data with launcher ownership checks before startup.
    saved = load_recovery(data, root, data["sha"])
    if publishing:
        # Both renames landed. There is no proof PM finished. Replay publication
        # in place and on failure keep both trees and the verification hold.
        from gateway.status import get_running_pid
        from hermes_cli.update_cmd_windows import _detect_venv_python_processes

        if get_running_pid() or _detect_venv_python_processes(project_root=root):
            raise GatewayStillRunning("Close gateway and environment holders before retrying activation.")
        probe(root)
        run_complete_install(root, previous, data.get("features"))
        _record_installation(root, data, previous)
    return {**data, "backup": saved["backup"], "previous": str(previous)}


def restart_candidate(root: Path) -> dict | None:
    if held := _held_activation(root):
        from hermes_cli.update_protection.archive import load_recovery, RECOVERY_HELP
        if held.get("installed") or not Path(held["candidate"]).is_dir():
            cmd = subprocess.list2cmdline(activation_command(root, held))
            raise ValueError(f"{RECOVERY_HELP} Run from outside the install: {cmd}")
        load_recovery(held, root, held["sha"], idle=False)
    data = load_pending(root)
    if data:
        _refuse_elevated()
    if data and not Path(data["candidate"]).is_dir():
        # Promoted (marker removal failed) or deleted: nothing can ever activate from it.
        consume_marker(_marker(root))
        raise ValueError("Stale staged-candidate marker removed (its candidate directory is gone); "
                         "run /restart again for an ordinary restart.")
    if data:
        _require_owner(root)
        _validate(root, data)
    return data


def activation_command(root: Path, data: dict) -> list[str]:
    """Use the candidate interpreter at its current location, including a mid-publication retry."""
    candidate = Path(data["candidate"])
    promoted = data.get("installed") or (data.get("cutover") == "swapping" and not lexists(candidate))
    return [str(candidate_python(root if promoted else candidate)), "-I", "-m", MODULE,
            "--root", str(root), "--activate-stage", data["token"]]


def _validate(root: Path, data: dict) -> None:
    _clean(root)
    candidate = Path(data["candidate"])
    _clean(candidate)
    if (_git(root, "rev-parse", "HEAD") != data["previous_sha"]
            or _git(candidate, "rev-parse", "HEAD") != data["sha"]):
        raise ValueError("Installed or staged revision changed; refusing activation.")
    if not candidate_python(candidate).is_file():
        raise ValueError("Staged dependency environment is missing.")
    from hermes_cli.update_pin_stage_features import missing_platform_extras
    if missing := missing_platform_extras(candidate):
        names = ", ".join(f"{platform} (extra '{extra}')" for extra, platform in sorted(missing.items()))
        raise ValueError(
            f"Staged environment lacks dependencies for configured platform(s): {names}. Refusing "
            "activation; the running gateway is unchanged. Run `hermes pm install --extra "
            f"{sorted(missing)[0]}` in the active install, move this candidate's pending marker aside, "
            "and stage again so the extra is carried.")


def activate(root: Path, token: str) -> dict:
    _refuse_elevated()
    root = root.resolve()
    data = load_pending(root, token)
    if data is None:
        raise ValueError("No staged candidate.")
    from hermes_cli.update_protection.archive import capture, load_recovery, save_recovery
    if not lexists(root) and data.get("cutover") == "swapping" and not data.get("installed"):
        # Interrupted between the two renames. Return only the proved code tree
        # to the vacant name. Never extract home data or replace an existing root.
        previous = _retained_checkout(root, data)
        _require_owner(previous)
        _validate(previous, data)
        load_recovery(data, root, data["sha"], idle=False)
        rename_with_retry(previous, root)
    _require_owner(root)
    _validate(root, data)
    from gateway.status import get_running_pid
    if get_running_pid():
        raise GatewayStillRunning("Gateway is still running; only explicit /restart may drain it before activation.")
    from hermes_cli.update_cmd_windows import _detect_venv_python_processes
    if _detect_venv_python_processes(project_root=root):
        raise ValueError("The installed environment still has live holders; close them and retry. Never use --force-venv.")
    candidate = Path(data["candidate"])
    previous = root.parent / f".{root.name}.previous-{token}"
    if lexists(previous):
        raise ValueError(f"Retained previous installation already exists: {previous}")
    from utils import atomic_json_write
    from hermes_cli.update_pause_record import _mutex
    with _mutex():
        if "unverified_backup" in data:
            saved = load_recovery(data, root, data["sha"], untouched=True)["backup"]
        else:
            saved = capture(checkout=root)
        # A full archive can take minutes. Recheck both generations and ownership before renaming.
        _require_owner(root)
        _validate(root, data)
        if get_running_pid() or _detect_venv_python_processes(project_root=root):
            raise GatewayStillRunning("A gateway or environment holder appeared during the backup.")
        if "unverified_backup" not in data:
            data.update(unverified_backup=saved["id"], recovery_digest=save_recovery(saved, root, data["sha"]))
        data["cutover"] = "swapping"
        atomic_json_write(_marker(root), data, fsync_dir=True)

    def release_rollback() -> None:
        # Only a proved rollback may start the original gateway and invalidate this baseline.
        _validate(root, data)
        data.pop("unverified_backup")
        data.pop("recovery_digest")
        data.pop("cutover")
        atomic_json_write(_marker(root), data, fsync_dir=True)

    # Leave the current directory outside BOTH rename targets on Windows.
    try:
        os.chdir(root.parent)
        rename_with_retry(root, previous)
    except OSError:
        release_rollback()
        raise
    try:
        rename_with_retry(candidate, root)
    except OSError:
        rename_with_retry(previous, root)
        release_rollback()
        raise
    try:
        probe(root)
        # Dependencies are published only after the cheap relocation probe. A sync that
        # fails commits nothing; one that commits and then fails (launcher publication)
        # leaves PM on the new lock, which the rollback below must undo.
        run_complete_install(root, previous, data.get("features"))
    except BaseException as exc:
        rename_with_retry(root, candidate)
        rename_with_retry(previous, root)
        if isinstance(exc, subprocess.CalledProcessError) and exc.returncode == SYNC_COMMITTED_EXIT:
            _restore_pm_state(root, candidate)
        release_rollback()
        raise
    _record_installation(root, data, previous)
    return {**data, "backup": saved}


def _restore_pm_state(root: Path, candidate: Path) -> None:
    """Re-sync PM to the restored tree after a publication that committed and then failed."""
    from hermes_cli.update_receipt import record_step
    try:
        run_resync_previous(root, candidate)
    except BaseException:
        message = (
            "Dependency publication failed after PM committed the candidate's lock. "
            "The previous tree was restored, but PM could not re-sync. Keep gateways stopped "
            "and preserve both trees and the backup. Manually review and reconcile PM state "
            "with the restored tree before retrying the original --activate-stage command."
        )
        record_step("pm_state_restore", False, message)
        raise RuntimeError(message) from None
    record_step("pm_state_restore", True, "PM re-synced to the restored previous tree")


def run_stage_command(args, root: Path) -> None:
    # Command boundary: before the lock, receipts, recovery or any gateway launch, which would
    # otherwise start an elevated gateway (the recovery path relaunches a stopped one).
    _refuse_elevated()
    from hermes_cli.update_lock import UpdateLock
    from hermes_cli.update_receipt import begin_update_receipt, finalize_update_receipt, record_step
    # The executing candidate's package paths disappear on promotion. Receipt
    # finalization must not depend on a first import from those vanished paths.
    from hermes_cli import (process_identity, runtime_state, update_receipt,  # noqa: F401
                            update_serve_obligations, version_info)
    promoted = False
    lock = UpdateLock()
    if not lock.acquire():
        if not args.stage and not _held_activation(root):
            # /restart already drained the gateway; the old install is untouched, so bring it back.
            recover_gateway(root, wait_s=GATEWAY_EXIT_WAIT_S)
        raise ValueError("Another native update is running.")
    begin_update_receipt()
    try:
        if args.stage:
            data = stage(root, args.stage, args.branch or "live")
            record_step("stage", True, f"previous_sha={data['previous_sha']}; target_sha={data['sha']}; candidate={data['candidate']}; active installation unchanged")
            print(f"Staged {data['sha']}. Active gateway unchanged. /restart activates only once the staged handler is installed and loaded.")
            print("First deployment: explicitly stop the native gateway, then run from outside both trees:")
            print(subprocess.list2cmdline(activation_command(root, data)))
        else:
            promoted = True  # A bad recovery record must never trigger an automatic launch.
            held = _held_activation(root)
            if held and (held.get("installed") or not Path(held["candidate"]).is_dir()):
                data = _retry_activation(root, held, args.activate_stage)
            else:
                promoted = False
                data = activate(root, args.activate_stage)
                promoted = True
            record_step("activate", True, f"previous_sha={data['previous_sha']}; target_sha={data['sha']}; previous={data['previous']}")
            # Fresh code/environment owns native launch, never the pre-swap interpreter.
            env = clean_env()
            # Never rename after a spawn attempt: even a nonzero CLI result or a
            # missing pid file cannot exclude a child still booting from root.
            python = str(candidate_python(root))
            # Promotion is committed. A failed migration or comparison must leave writers stopped.
            subprocess.run([python, "-I", "-c",
                            "import json, sys; from hermes_cli.update_protection.archive import verify_data; "
                            "verify_data(json.load(sys.stdin))"],
                           input=json.dumps(data["backup"]), text=True, cwd=root.parent, env=env, check=True)
            record_step("post_update_integrity", True, data["backup"]["id"])
            if not consume_marker(_marker(root)):
                raise ValueError("Unable to retire the staged verification record. Keep gateways stopped and retry activation.")
            subprocess.run([python, "-I", "-m", "hermes_cli.update_pin_stage_recovery"],
                           cwd=root.parent, env=env, check=True)
            subprocess.run([python, "-I", "-c",
                            f"from {MODULE} import _verify_started_gateway; "
                            f"_verify_started_gateway({data['sha']!r})"],
                           cwd=root.parent, env=env, check=True, timeout=40)
        finalize_update_receipt("success")
    except BaseException as exc:
        record_step("stage" if args.stage else "activate", False, str(exc))
        # Preparation never touches the gateway. Activation was user-requested;
        # if cutover refused/rolled back, recover the untouched old install using
        # its native start rather than strand the gateway after the manual drain.
        # An elevated refusal must not start the old gateway from the elevated token it refused.
        if (not args.stage and not promoted and not isinstance(exc, ElevatedSession)
                and not _held_activation(root)):
            # The watcher fires at its drain deadline even if the gateway is still exiting.
            recover_gateway(root, wait_s=GATEWAY_EXIT_WAIT_S if isinstance(exc, GatewayStillRunning) else 0.0)
        finalize_update_receipt("failed")
        raise
    finally:
        lock.release()


def _verify_started_gateway(sha: str, timeout_s: float = 15.0) -> None:
    """Fresh promoted interpreter: stable process discovery AND matching live SHA.

    Native start may return zero after a printed failure. Old status can also
    survive startup, so poll identity instead of treating one stale read as final.
    """
    from hermes_cli.gateway_windows import _live_gateway_pids, _wait_for_gateway_ready
    from gateway.status import read_runtime_status
    if not _wait_for_gateway_ready(timeout_s=timeout_s):
        raise ValueError("Native gateway start did not become ready.")
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        status = read_runtime_status() or {}
        if status.get("code_sha") == sha and status.get("pid") in _live_gateway_pids(False):
            return
        time.sleep(0.2)
    raise ValueError("Native start did not attest the pinned candidate SHA from a live gateway; inspect gateway status.")


if __name__ == "__main__":
    # Bootstrap: explicit user activation from the prepared interpreter after a native stop.
    import argparse
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, required=True)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--activate-stage")
    mode.add_argument("--stage", metavar="SHA")
    parser.add_argument("--branch", default="live")
    options = parser.parse_args()
    run_stage_command(options, options.root)
