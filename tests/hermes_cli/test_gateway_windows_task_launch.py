"""A Windows gateway start runs this home's verified, enabled Scheduled Task; anything else is unchanged.

The task puts the gateway outside the starting session's Job Object. Everything here is faked
(``schtasks``, the process table, the spawn); the real Job Object teardown is in ``test_gateway_job_teardown_live.py``.
"""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import pytest

from hermes_cli import gateway_runtime_service as service
from hermes_cli import gateway_windows as gw
from hermes_cli import update_cmd_windows
from hermes_cli import gateway_windows_launch as launch
from hermes_cli.gateway_windows_launch import TaskUnreadable, launch_gateway, resolve_task

pytestmark = pytest.mark.platforms("windows")

TASK = service.ExistingService("windows", ("schtasks.exe", "/Run", "/TN", "Hermes_Gateway_test"))


class World:
    """Fake Task Scheduler and process table. ``run_codes`` are the ``/Run`` results in order."""

    def __init__(self, monkeypatch, *, discover=TASK, run_codes=(0,), starts_on_run=(True,)):
        self.runs: list[list[str]] = []
        self.spawns: list[Path | None] = []
        self.run_codes, self.starts_on_run, self.up = list(run_codes), list(starts_on_run), False

        def discover_service(home, *, deadline):
            if isinstance(discover, BaseException):
                raise discover
            return discover

        monkeypatch.setattr(service, "discover_existing_gateway_service", discover_service)
        monkeypatch.setattr(gw, "_assert_windows", lambda: None)
        monkeypatch.setattr(gw, "_exec_schtasks", self.run)
        monkeypatch.setattr(gw, "_spawn_detached", self.spawn)
        monkeypatch.setattr(gw, "_wait_for_gateway_ready", lambda **_: [777] if self.up else [])

    def run(self, args):
        self.runs.append(list(args))
        code = self.run_codes[min(len(self.runs), len(self.run_codes)) - 1]
        if code == 0 and self.starts_on_run[min(len(self.runs), len(self.starts_on_run)) - 1]:
            self.up = True
        return code, "", "refused" if code == 1 else ""

    def spawn(self, home=None, **_):
        self.spawns.append(home)
        self.up = True
        return 4242


@pytest.fixture(autouse=True)
def _no_wait(monkeypatch, tmp_path):
    monkeypatch.setenv("HERMES_HOME", str(tmp_path))
    monkeypatch.setattr(launch, "_READY_S", 0.0)


def test_verified_enabled_task_is_run_and_nothing_is_spawned(monkeypatch):
    world = World(monkeypatch)
    assert launch_gateway() == launch.VIA_TASK
    assert world.runs == [["/Run", "/TN", "Hermes_Gateway_test"]] and not world.spawns


@pytest.mark.parametrize("discovered", [
    None,  # no task, or a Startup-folder entry
    service.RuntimeStartError("service_disabled"),
    service.RuntimeStartError("profile_mismatch"),
    service.RuntimeStartError("service_account_mismatch"),
    service.RuntimeStartError("service_identity_unverified"),  # a customised registration
])
def test_any_task_that_is_not_ours_and_enabled_starts_directly(monkeypatch, discovered):
    world = World(monkeypatch, discover=discovered)
    assert launch_gateway() == launch.VIA_SPAWN
    assert not world.runs and len(world.spawns) == 1


@pytest.mark.parametrize("failure", [TimeoutError(), service.RuntimeStartError("service_manager_unavailable")])
def test_unreadable_task_with_the_gateway_down_starts_directly_and_warns(monkeypatch, capsys, failure):
    world = World(monkeypatch, discover=failure)
    assert launch_gateway() == launch.VIA_SPAWN
    assert not world.runs and len(world.spawns) == 1
    assert "may end with this session" in capsys.readouterr().out


@pytest.mark.parametrize("first", [
    TimeoutError(), service.RuntimeStartError("service_identity_unverified", detail="schtasks.exe /Query /XML exited 1")])
def test_a_failed_query_is_retried_once(monkeypatch, first):
    calls = []
    outcomes = [first, TASK]

    def discover(home, *, deadline):
        calls.append(home)
        outcome = outcomes.pop(0)
        if isinstance(outcome, BaseException):
            raise outcome
        return outcome

    monkeypatch.setattr(service, "discover_existing_gateway_service", discover)
    assert resolve_task() is TASK and len(calls) == 2


def test_refused_run_starts_directly_so_the_gateway_is_never_left_down(monkeypatch, capsys):
    world = World(monkeypatch, run_codes=(1,))
    assert launch_gateway() == launch.VIA_SPAWN
    assert len(world.runs) == 2 and len(world.spawns) == 1
    assert "refused" in capsys.readouterr().out


@pytest.mark.parametrize("code", [0, 124])
def test_accepted_or_timed_out_run_without_a_gateway_never_spawns_a_competitor(monkeypatch, code):
    world = World(monkeypatch, run_codes=(code,), starts_on_run=(False,))
    assert launch_gateway() == launch.VIA_TASK
    assert len(world.runs) == 2 and not world.spawns


def test_run_dropped_by_ignore_new_is_repeated_once(monkeypatch):
    world = World(monkeypatch, starts_on_run=(False, True))
    assert launch_gateway() == launch.VIA_TASK
    assert len(world.runs) == 2 and not world.spawns


def test_restart_with_an_unreadable_task_stops_nothing(monkeypatch, capsys):
    """Through ``hermes gateway restart``: it answers a RuntimeError from the Windows backend with its own
    stop and a foreground run, and a wedged Task Scheduler also makes ``is_installed()`` False."""
    from hermes_cli import gateway

    World(monkeypatch, discover=TimeoutError())
    stopped = []
    monkeypatch.setattr(gw, "stop", lambda **_: stopped.append("service"))
    monkeypatch.setattr(gw, "is_installed", lambda: False)
    monkeypatch.setattr(gateway, "_refuse_from_inside_gateway", lambda *_: None)
    monkeypatch.setattr(gateway, "_reap_unsupervised_gateway_orphans", lambda: None)
    monkeypatch.setattr(gateway, "_installed_service_kind_for", lambda *_: "windows")
    monkeypatch.setattr(gateway, "stop_profile_gateway", lambda: stopped.append("fallback"))
    monkeypatch.setattr("hermes_cli.gateway_supervised_restart.start_restart_replacement", lambda *a, **k: stopped.append("run"))
    with pytest.raises(SystemExit) as refused:
        gateway._cmd_restart(SimpleNamespace())
    assert not stopped and "Nothing was stopped" in str(refused.value)


def test_a_missing_launcher_is_not_an_unreadable_task(monkeypatch):
    """The task was read; retrying cannot bring its launcher back, so restart must not refuse forever."""
    failure = service.RuntimeStartError("service_manager_unavailable")
    failure.__cause__ = FileNotFoundError("Hermes_Gateway_test.vbs")
    World(monkeypatch, discover=failure)
    assert resolve_task() is None


def test_start_resolves_the_task_after_reconciling_it(monkeypatch):
    world = World(monkeypatch)
    order = []
    monkeypatch.setattr(gw, "_print_start_attestation_warning", lambda: None)
    monkeypatch.setattr(gw, "_gateway_pids", list)
    monkeypatch.setattr(gw, "is_task_registered", lambda: True)
    monkeypatch.setattr(gw, "reconcile_scheduled_task", lambda name: order.append("reconcile") or False)
    monkeypatch.setattr(gw, "get_task_name", lambda: "Hermes_Gateway_test")
    monkeypatch.setattr(gw, "_report_gateway_start", lambda via: order.append(via))
    discover = service.discover_existing_gateway_service
    monkeypatch.setattr(service, "discover_existing_gateway_service", lambda *a, **k: order.append("resolve") or discover(*a, **k))
    gw.start()
    assert order == ["reconcile", "resolve", launch.VIA_TASK] and world.runs


@pytest.fixture
def resume(monkeypatch, tmp_path):
    """``_relaunch_paused_gateways`` for profile ``p`` with its old PID alive or gone."""
    watched, started = [], []
    monkeypatch.setattr("hermes_cli.profiles.get_profile_dir", lambda name: tmp_path / name)
    monkeypatch.setattr("hermes_cli.gateway.launch_detached_profile_gateway_restart",
                        lambda profile, pid: watched.append(profile) or True)
    monkeypatch.setattr(update_cmd_windows, "launch_gateway", lambda home, task: started.append((home, task)))

    def run(*, holder, task):  # ``holder``: birth time of the process on the old PID now, None when it is free
        monkeypatch.setattr("hermes_cli.update_lock.incarnation_live", lambda pid, ct: holder is not None and ct == holder)
        monkeypatch.setattr(update_cmd_windows, "resolve_task", task if callable(task) else lambda home: task)
        launched, _ = update_cmd_windows._relaunch_paused_gateways({"p": 4321}, [], {"4321": "ct:100.000"})
        return launched, watched, started

    return run


@pytest.mark.parametrize("holder", [None, "ct:200.000"])  # gone, or its PID reused by an unrelated process
def test_resume_runs_the_task_when_the_old_process_is_gone(resume, tmp_path, holder):
    launched, watched, started = resume(holder=holder, task=TASK)
    assert launched == {"p": 4321} and started == [(tmp_path / "p", TASK)] and not watched


def test_resume_keeps_the_watcher_while_the_old_process_is_alive(resume):
    launched, watched, started = resume(holder="ct:100.000", task=TASK)
    assert launched == {"p": 4321} and watched == ["p"] and not started


@pytest.mark.parametrize("task", [None, TaskUnreadable("unreadable"), ValueError("unexpected")])
def test_resume_keeps_the_watcher_without_a_usable_task(resume, task):
    def resolve(home):
        if isinstance(task, BaseException):
            raise task
        return task

    launched, watched, started = resume(holder=None, task=resolve)
    assert launched == {"p": 4321} and watched == ["p"] and not started
