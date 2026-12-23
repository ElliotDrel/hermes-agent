"""The keep-alive task starts a dead gateway again, and never one that was stopped (HERMES-FORK-038).

Real ``wscript.exe`` runs the keep-alive launcher against a real, disposable Scheduled Task that stands in
for the gateway's own; the rest fakes ``schtasks``.
"""
import os
import subprocess
import time
import uuid
from pathlib import Path

import pytest

from gateway.lifecycle_ledger import record_startup
from hermes_cli import gateway_windows as gw
from hermes_cli import gateway_windows_keepalive as keepalive
from hermes_cli import gateway_windows_launch as launch
from hermes_cli.update_lock import MARKER_NAME
from tests.waiting import wait_until

pytestmark = pytest.mark.platforms("windows")


@pytest.fixture
def gateway_task(tmp_path):
    """A demand-start task (no approval needed) that adds a line to ``ran``."""
    name, ran = f"Hermes_Gateway_test{uuid.uuid4().hex[:8]}", tmp_path / "ran"
    action = tmp_path / "gateway.vbs"
    action.write_text(f'CreateObject("Scripting.FileSystemObject").OpenTextFile("{ran}", 8, True).WriteLine "run"\r\n', encoding="utf-16", newline="")
    xml = tmp_path / "task.xml"
    xml.write_text(keepalive.re.sub("<Triggers>.*</Triggers>", "", keepalive._task_xml(action, gw._resolve_task_user()),
                                    flags=keepalive.re.DOTALL), encoding="utf-16", newline="")
    code, out, err = gw._exec_schtasks(["/Create", "/F", "/TN", name, "/XML", str(xml)])
    assert code == 0, err or out
    yield name, ran
    gw._exec_schtasks(["/Delete", "/F", "/TN", name])


@pytest.mark.parametrize("held, age_minutes, starts", [
    (None, 0, True),
    ("gateway-service/stopped", 0, False),
    (MARKER_NAME, 0, False),                                    # an update is replacing the files
    (MARKER_NAME, keepalive.UPDATE_MAX_MINUTES + 1, True),      # a killed updater left its marker
])
def test_a_tick_runs_the_gateway_task_unless_stopped_or_updating(tmp_path, gateway_task, held, age_minutes, starts):
    name, ran = gateway_task
    home = tmp_path / "home"
    (home / "gateway-service").mkdir(parents=True)
    if held:
        (home / held).write_text("", encoding="utf-8")
        then = time.time() - age_minutes * 60
        os.utime(home / held, (then, then))
    vbs = tmp_path / "keepalive.vbs"
    # Waiting for schtasks makes each request finished, not just begun, when wscript returns.
    vbs.write_text(keepalive._script(name, home).replace(", 0, False", ", 0, True"), encoding="utf-16", newline="")
    wscript = Path(os.environ.get("SystemRoot", r"C:\Windows")) / "System32" / "wscript.exe"

    def tick():
        assert subprocess.run([str(wscript), "//B", "//Nologo", str(vbs)], timeout=60, check=False).returncode == 0

    tick()
    if starts:
        wait_until(ran.exists, timeout=30)
        return
    (home / held).unlink()
    tick()  # the only run there may be is this one's
    wait_until(ran.exists, timeout=30)
    assert ran.read_text(encoding="ascii").splitlines() == ["run"]


class Tasks:
    """Fake Task Scheduler: ``names`` are the registered tasks."""

    def __init__(self, monkeypatch, tmp_path, *names):
        self.names, self.xml = set(names), ""
        monkeypatch.setenv("HERMES_HOME", str(tmp_path))
        monkeypatch.setattr(gw, "_startup_dir", lambda: tmp_path / "startup")
        monkeypatch.setattr(gw, "get_task_name", lambda: "Hermes_Gateway_t")
        monkeypatch.setattr(gw, "_exec_schtasks", self.run)

    def run(self, args, **_):
        name = args[args.index("/TN") + 1]
        if args[0] == "/Create":
            self.names.add(name)
            self.xml = Path(args[args.index("/XML") + 1]).read_text(encoding="utf-16")
        known = name in self.names
        if args[0] == "/Delete":
            self.names.discard(name)
        return (0 if known else 1), "", "" if known else "cannot find"


def test_a_task_left_behind_by_a_removed_keepalive_does_nothing(tmp_path, monkeypatch):
    """An upgrade or rollback to a Hermes without this module: its ``gateway stop`` leaves no flag."""
    module = tmp_path / "gateway_windows_keepalive.py"
    monkeypatch.setattr(keepalive, "__file__", str(module))
    ran = tmp_path / "ran"
    script = keepalive._script("unused", tmp_path)
    request = script.splitlines()[-1]
    vbs = tmp_path / "keepalive.vbs"
    vbs.write_text(script.replace(request, f'fso.CreateTextFile "{ran}"'), encoding="utf-16", newline="")
    wscript = Path(os.environ.get("SystemRoot", r"C:\Windows")) / "System32" / "wscript.exe"
    for present in (False, True):
        if present:
            module.touch()
        subprocess.run([str(wscript), "//B", "//Nologo", str(vbs)], timeout=60, check=True)
        assert ran.exists() is present


def test_it_is_registered_only_beside_a_gateway_task_and_goes_with_it(monkeypatch, tmp_path):
    tasks = Tasks(monkeypatch, tmp_path)
    keepalive.install_keepalive()
    assert not tasks.names  # Startup-entry installs have no task to run
    tasks.names.add("Hermes_Gateway_t")
    keepalive.install_keepalive()
    assert tasks.names == {"Hermes_Gateway_t", "Hermes_KeepAlive_t"}
    leaves = gw._task_xml_leaf_values(tasks.xml)
    assert leaves["Task/Triggers/TimeTrigger/Repetition/Interval"] == keepalive.INTERVAL
    assert not any("LogonTrigger" in leaf for leaf in leaves)
    gw.uninstall()
    assert not tasks.names


def test_a_stop_holds_until_the_next_start_and_a_restart_never_holds(monkeypatch, tmp_path):
    Tasks(monkeypatch, tmp_path)
    monkeypatch.setattr(gw, "_gateway_pids", list)
    monkeypatch.setattr(gw, "_spawn_detached", lambda **_: 1)
    monkeypatch.setattr(launch, "resolve_task", lambda *_: None)
    flag = keepalive.stopped_flag(tmp_path)
    flag.parent.mkdir()
    gw.stop()
    assert flag.exists()
    launch.launch_gateway()
    assert not flag.exists()
    gw.stop()
    record_startup(tmp_path)  # a sign-in runs the gateway's own task, not ``launch_gateway``
    assert not flag.exists()
    # A restart that dies between its stop and its start must be repaired by the next tick.
    monkeypatch.setattr(gw, "_wait_for_gateway_absent", lambda **_: False)
    with pytest.raises(RuntimeError):
        gw.restart()
    assert not flag.exists()
