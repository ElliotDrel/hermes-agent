import contextlib
from uuid import uuid4

import psutil
import pytest

from hermes_cli.local_runtime.processes import _WindowsJob
from terminal_backends import environment
from terminal_backends.local import LocalEnvironment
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
