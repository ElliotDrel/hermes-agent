"""The Windows launcher starts the gateway again after a watchdog crash, and only then (HERMES-FORK-038).

Real ``wscript.exe`` runs the installer's ``gateway.vbs`` in a temporary home. The stand-in gateway is
a real interpreter that claims the lifecycle ledger and then leaves the way the scenario says: the
crash is the real loop-liveness watchdog firing on a blocked loop, the others are the ledger's own
exit record with the code that producer uses.
"""
import json
import os
import subprocess
import sys
from pathlib import Path

import psutil
import pytest

from hermes_cli import gateway_windows
from hermes_cli.gateway_runtime_service_identity import _vbs_identity
from hermes_cli.gateway_windows_crash_relaunch import MAX_RELAUNCHES
from hermes_cli.update_lock import MARKER_NAME
from tests.waiting import wait_until

_STAND_IN = r'''
import asyncio, sys, threading
from pathlib import Path

from gateway import lifecycle_ledger, shutdown_watchdog

runs = Path(sys.argv[1])
plan = sys.argv[2].split(",")
with runs.open("a", encoding="ascii") as fh:
    fh.write("run\n")
step = plan[min(len(runs.read_text(encoding="ascii").splitlines()), len(plan)) - 1]
if step == "refused":
    raise SystemExit(75)
lifecycle_ledger.record_startup()
if step == "wedge":
    async def wedged():
        shutdown_watchdog.start_loop_liveness_watchdog(
            asyncio.get_running_loop(), probe_interval=0.05, probe_timeout=0.05, max_strikes=1)
        threading.Event().wait(60)  # blocks the loop: the watchdog thread ends the process
    asyncio.run(wedged())
code = int(step)
lifecycle_ledger.mark_exited(code)  # the graceful funnel every planned exit passes through
raise SystemExit(code)
'''


def _launcher(tmp_path, monkeypatch, plan):
    """The installer's launcher for a temporary home, its interpreter replaced by the stand-in."""
    home = tmp_path / "home"
    (home / "logs").mkdir(parents=True)
    runs = tmp_path / "runs"
    stand_in = tmp_path / "stand_in.py"
    stand_in.write_text(_STAND_IN, encoding="utf-8")
    stub = tmp_path / "gateway.cmd"
    stub.write_text(f'@"{sys.executable}" "{stand_in}" "{runs}" {plan}\r\n@set code=%ERRORLEVEL%\r\n'
                    f'@echo.>"{tmp_path / "gone"}"\r\n@exit /b %code%\r\n', encoding="ascii")
    monkeypatch.setattr(gateway_windows, "_resolve_detached_python", lambda exe: (str(stub), tmp_path / "venv", []))
    script = gateway_windows._build_gateway_vbs_script(str(stub), str(tmp_path), str(home), "")
    vbs = tmp_path / "gateway.vbs"
    vbs.write_text(script, encoding="utf-16", newline="")
    return home, vbs, runs


def _run(vbs: Path, while_running=None) -> int:
    wscript = Path(os.environ.get("SystemRoot", r"C:\Windows")) / "System32" / "wscript.exe"
    with subprocess.Popen([str(wscript), "//B", "//Nologo", str(vbs)], stdin=subprocess.DEVNULL,
                          stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL) as launcher:
        try:
            if while_running:
                while_running(launcher)
            return launcher.wait(timeout=240)
        finally:
            launcher.kill()  # only reached with a live launcher when the wait above timed out or raised


def _launcher_log(home: Path) -> list[str]:
    log = home / "logs" / "gateway-exit-diag.log"
    lines = log.read_text(encoding="utf-8").splitlines() if log.exists() else []
    return [tag for tag in (json.loads(line).get("tag", "") for line in lines) if tag.startswith("launcher.")]


@pytest.mark.platforms("windows")
def test_a_watchdog_crash_gets_one_new_gateway(tmp_path, monkeypatch):
    home, vbs, runs = _launcher(tmp_path, monkeypatch, "wedge,0")
    assert _run(vbs) == 0  # the second gateway's own exit: the launcher waited for it too
    assert runs.read_text(encoding="ascii").splitlines() == ["run", "run"]
    assert _launcher_log(home) == ["launcher.crash_relaunch"]


@pytest.mark.platforms("windows")
def test_repeated_crashes_stop_at_the_cap_with_a_log_line(tmp_path, monkeypatch):
    home, vbs, runs = _launcher(tmp_path, monkeypatch, "wedge")
    assert _run(vbs) == 75
    assert len(runs.read_text(encoding="ascii").splitlines()) == 1 + MAX_RELAUNCHES
    assert _launcher_log(home) == ["launcher.crash_relaunch"] * MAX_RELAUNCHES + ["launcher.crash_relaunch_gave_up"]


@pytest.mark.platforms("windows")
@pytest.mark.parametrize("plan, held", [
    ("0", None),                              # hermes gateway stop: a drained exit
    ("75", None),                             # an update's pause, a refused second gateway: the owner relaunches
    ("wedge", ".gateway-planned-stop.json"),  # wedged while a stop was waiting for it
    ("wedge", MARKER_NAME),                   # wedged while an update holds the install
])
def test_a_stop_or_an_update_is_never_followed_by_a_relaunch(tmp_path, monkeypatch, plan, held):
    """The launcher has returned by the time this asserts, so no later moment can start a gateway:
    an update may take as long as it likes."""
    home, vbs, runs = _launcher(tmp_path, monkeypatch, plan)
    if held:
        (home / held).write_text("{}", encoding="utf-8")
    assert _run(vbs) == (0 if plan == "0" else 75)
    assert runs.read_text(encoding="ascii").splitlines() == ["run"]
    assert _launcher_log(home) == []


@pytest.mark.platforms("windows")
@pytest.mark.parametrize("held", [".gateway-planned-stop.json", MARKER_NAME])
def test_a_stop_or_an_update_that_begins_after_the_crash_cancels_the_relaunch(tmp_path, monkeypatch, held):
    """The updater finds no gateway to pause between a crash and its relaunch, so nothing else would
    keep the launcher from starting one on a checkout that is being replaced."""
    home, vbs, runs = _launcher(tmp_path, monkeypatch, "wedge")

    def begin(launcher):
        gone, wscript = tmp_path / "gone", psutil.Process(launcher.pid)
        wait_until(lambda: gone.exists() and not wscript.children(), timeout=60)  # the launcher is in its pause
        (home / held).write_text("{}", encoding="utf-8")

    assert _run(vbs, begin) == 75
    assert runs.read_text(encoding="ascii").splitlines() == ["run"]
    assert _launcher_log(home) == []


@pytest.mark.platforms("windows")
def test_an_earlier_crash_record_does_not_explain_this_exit(tmp_path, monkeypatch):
    """A gateway can exit 75 before it claims the ledger (a refused second gateway). The record it finds
    there is not its own, even when the clock says it is newer."""
    home, vbs, runs = _launcher(tmp_path, monkeypatch, "refused")
    ledger = home / "state" / "gateway.lifecycle.json"
    ledger.parent.mkdir()
    ledger.write_text('{"phase": "exited", "exit_reason": "loop_liveness_watchdog"}', encoding="utf-8")
    later = ledger.stat().st_mtime + 120
    os.utime(ledger, (later, later))
    assert _run(vbs) == 75
    assert runs.read_text(encoding="ascii").splitlines() == ["run"]


@pytest.mark.platforms("windows")
def test_an_uninstalled_launcher_does_not_relaunch(tmp_path, monkeypatch):
    """``hermes gateway uninstall`` removes the launcher file but not the launcher already running."""
    home, vbs, runs = _launcher(tmp_path, monkeypatch, "wedge")

    def uninstall(_launcher_process):
        wait_until(runs.exists, timeout=60)  # the gateway is up, so wscript has loaded the script
        vbs.unlink()

    assert _run(vbs, uninstall) == 75
    assert runs.read_text(encoding="ascii").splitlines() == ["run"]
    assert _launcher_log(home) == []
    assert runs.read_text(encoding="ascii").splitlines() == ["run"]
    assert _launcher_log(home) == []


@pytest.mark.platforms("any")
def test_the_relaunching_launcher_is_still_the_installers(tmp_path, monkeypatch):
    """Starting through the Scheduled Task depends on this check accepting the launcher; an edited
    relaunch rule is not the installer's."""
    monkeypatch.setattr(gateway_windows, "_resolve_detached_python", lambda exe: (exe, tmp_path / "venv", []))
    home = tmp_path / "home"
    script = gateway_windows._build_gateway_vbs_script(str(tmp_path / "python.exe"), str(tmp_path), str(home), "")
    configured, argv = _vbs_identity(script)
    assert configured == str(home) and argv[-2:] == ["gateway", "run"]
    with pytest.raises(ValueError):
        _vbs_identity(script.replace(f"crashes > {MAX_RELAUNCHES}", "crashes > 999"))
