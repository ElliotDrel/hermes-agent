import contextlib
import subprocess
import sys
from uuid import uuid4

import psutil
import pytest

from hermes_cli.local_runtime.processes import WindowsForegroundProcess, _WindowsJob
from terminal_backends import environment
from terminal_backends.local import LocalEnvironment
from terminal_backends.process_registry import ProcessRegistry
from tests.waiting import wait_until


def _sleeps(*durations):
    children = []
    for proc in psutil.process_iter(["name"]):
        if (proc.info["name"] or "").lower() != "sleep.exe":
            continue
        with contextlib.suppress(psutil.NoSuchProcess, psutil.AccessDenied):
            argv = " ".join(proc.cmdline())
            if any(duration in argv for duration in durations):
                children.append(proc)
    return children


@pytest.mark.platforms("windows")
def test_foreground_cleanup_kills_pipeline_but_spares_background_services(tmp_path, monkeypatch):
    env = LocalEnvironment(cwd=str(tmp_path))
    timeout_left, timeout_right, interrupted, daemon = durations = [
        f"45.{uuid4().int}" for _ in range(4)
    ]
    shells = []
    try:
        proc = env._run_bash(f"sleep {timeout_left} | sleep {timeout_right}")
        shells.append(proc)
        wait_until(lambda: len(_sleeps(timeout_left, timeout_right)) == 2, timeout=10, what="pipeline sleeps")
        result = env._wait_for_process(proc, timeout=2)
        assert result.get("hermes_timed_out"), result
        wait_until(lambda: not _sleeps(timeout_left, timeout_right), timeout=5, what="pipeline sleeps terminated")
        result = env.execute(f"sleep {daemon} >/dev/null 2>&1 &", timeout=10)
        assert result["returncode"] == 0, result
        wait_until(lambda: _sleeps(daemon), timeout=5, what="background service")
        proc = env._run_bash(f"sleep {interrupted} | cat")
        shells.append(proc)
        wait_until(lambda: _sleeps(interrupted), timeout=10, what="interruptible sleep")
        monkeypatch.setattr(environment, "is_interrupted", lambda: True)
        result = env._wait_for_process(proc, timeout=10)
        assert result.get("hermes_interrupted"), result
        wait_until(lambda: not _sleeps(interrupted), timeout=5, what="interrupted sleep terminated")
        assert _sleeps(daemon), "a completed command's background service died"
    finally:
        for shell in shells:
            if shell.poll() is None:
                env._kill_process(shell)
        remaining = _sleeps(*durations)
        for proc in remaining:
            with contextlib.suppress(psutil.NoSuchProcess):
                proc.kill()
        psutil.wait_procs(remaining, timeout=5)
        env.cleanup()


@pytest.mark.platforms("windows")
def test_foreground_job_survives_handoff_until_registry_kill(tmp_path, monkeypatch):
    env = LocalEnvironment(cwd=str(tmp_path))
    registry = ProcessRegistry()
    duration = f"45.{uuid4().int}"
    proc = env._run_bash(f"sleep {duration} | cat")

    def adopt(child, output, held_back):
        session = registry.adopt_local(child, command="pipeline", cwd=str(tmp_path), notify_on_complete=False)
        return {"session_id": session.id}

    try:
        wait_until(lambda: _sleeps(duration), timeout=10, what="pipeline child")
        monkeypatch.setattr(environment, "consume_yield", lambda tid: True)
        handed = env._wait_for_process(proc, timeout=10, yield_handler=adopt)
        assert _sleeps(duration)
        assert registry.kill_process(handed["session_id"])["status"] == "killed"
        wait_until(lambda: not _sleeps(duration), timeout=5, what="handed-off child terminated")
    finally:
        env._kill_process(proc)
        for child in _sleeps(duration):
            with contextlib.suppress(psutil.NoSuchProcess):
                child.kill()
                child.wait(timeout=5)
        env.cleanup()


@pytest.mark.platforms("windows")
def test_abrupt_owner_exit_kills_foreground_job(tmp_path):
    duration = f"45.{uuid4().int}"
    code = (
        "import os, sys\n"
        "from terminal_backends.local import LocalEnvironment\n"
        "env = LocalEnvironment(cwd=sys.argv[1])\n"
        f"proc = env._run_bash('sleep {duration} | cat')\n"
        "sys.stdin.readline()\n"
        "os._exit(0)\n"
    )
    with subprocess.Popen([sys.executable, "-c", code, str(tmp_path)], stdin=subprocess.PIPE) as owner:
        try:
            wait_until(lambda: _sleeps(duration), timeout=20, what="owned pipeline")
            owner.communicate(b"exit\n", timeout=10)
            assert owner.returncode == 0
            wait_until(lambda: not _sleeps(duration), timeout=5, what="orphaned job terminated")
        finally:
            if owner.poll() is None:
                owner.communicate(timeout=10)
            for child in _sleeps(duration):
                with contextlib.suppress(psutil.NoSuchProcess):
                    child.kill()
                    child.wait(timeout=5)


@pytest.mark.platforms("windows")
def test_disarm_failure_keeps_service_and_command_result(tmp_path, monkeypatch, caplog):
    env = LocalEnvironment(cwd=str(tmp_path))
    duration = f"45.{uuid4().int}"
    # Keep the shell alive until the child has started, so a slow Git Bash launch
    # cannot be mistaken for a child killed by release.
    proc = env._run_bash(f"sleep {duration} >/dev/null 2>&1 & while [ ! -f ready ]; do sleep .1; done")
    assert isinstance(proc, WindowsForegroundProcess)

    def refuse(flags):
        raise OSError("cannot disarm")

    monkeypatch.setattr(proc.job, "_set_limits", refuse)
    try:
        service = wait_until(lambda: _sleeps(duration), timeout=15, what="service startup")[0]
        (tmp_path / "ready").touch()
        assert env._wait_for_process(proc, timeout=10)["returncode"] == 0
        assert service.is_running()
        assert "Could not disarm" in caplog.text
    finally:
        proc.job.close()
        env.cleanup()
    service.wait(timeout=5)


@pytest.mark.platforms("windows")
def test_failed_assignment_never_runs_the_command(tmp_path, monkeypatch):
    env = LocalEnvironment(cwd=str(tmp_path))
    assigned: list[psutil.Process] = []

    def reject(job, proc):
        assigned.append(psutil.Process(proc.pid))
        raise OSError("job assignment refused")

    monkeypatch.setattr(_WindowsJob, "assign", reject)
    try:
        with pytest.raises(OSError, match="job assignment refused"):
            proc = env._run_bash("touch ran")
            proc.communicate(timeout=5)
        assert assigned
        assigned[0].wait(timeout=5)
        assert not assigned[0].is_running()
        assert not (tmp_path / "ran").exists()
    finally:
        env.cleanup()
