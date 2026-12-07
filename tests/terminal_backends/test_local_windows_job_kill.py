"""Windows: terminal commands must not leave MSYS pipeline stages running after a kill.

Git Bash emulates fork/exec through short-lived stub processes, so a pipeline stage like
``find / ... | head`` ends up with a dead parent PID and ``taskkill /T`` (which walks parent
PIDs) never reaches it; neither does a psutil descendant snapshot. Those orphans used to keep
scanning the disk at full CPU until Hermes exited. LocalEnvironment now contains each command
in its own job object, terminates the job on timeout/interrupt, and hands it to the process
registry when the command yields to background (#69033, follow-up named on #69076). A background
job (ProcessRegistry.spawn_local) gets the same job: a kill reaches its pipeline stages, while the
job still outlives a crashed owner and a recovered (re-adopted) job keeps the PID-based kill.
"""

import contextlib
import json
import os
import subprocess
import sys
import time
import types
import uuid

import pytest

pytestmark = pytest.mark.platforms("windows")


def _alive(tag):
    """Probe processes carrying ``tag`` (name filter first: reading every cmdline is slow)."""
    import psutil
    out = []
    for p in psutil.process_iter(["name"]):
        try:
            if (p.info["name"] or "").lower() in ("find.exe", "head.exe", "bash.exe", "sleep.exe") \
                    and tag in " ".join(p.cmdline()):
                out.append(p)
        except (psutil.Error, OSError):
            pass
    return out


def _wait_gone(tag, seconds=5.0):
    deadline = time.monotonic() + seconds
    while _alive(tag) and time.monotonic() < deadline:
        time.sleep(0.2)
    return _alive(tag)


def _kill_all(tag):
    import psutil
    for p in _alive(tag):
        try:
            p.kill()
        except (psutil.Error, OSError):
            pass


def _spawn_pipeline(tag):
    """A _run_bash-style spawn of an MSYS pipeline whose stages outlive their stub parent."""
    import subprocess
    from hermes_cli._subprocess_compat import windows_hide_flags
    from terminal_backends.local import _find_bash, _popen_in_job_windows

    proc = _popen_in_job_windows(
        [_find_bash(), "-c", f"find /c/Windows -name {tag} 2>/dev/null | head -1; echo never"],
        stdout=subprocess.PIPE, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL,
        start_new_session=True, creationflags=windows_hide_flags())
    deadline = time.monotonic() + 10
    while not _alive(tag) and time.monotonic() < deadline:
        time.sleep(0.1)
    assert _alive(tag), "probe pipeline never started"
    return proc


def test_timeout_kills_msys_orphaned_pipeline_stage(tmp_path):
    from terminal_backends.local import LocalEnvironment

    tag = f"zz_hermes_jobkill_{uuid.uuid4().hex[:8]}"
    env = LocalEnvironment(cwd=str(tmp_path), timeout=30)
    try:
        result = env.execute(f"find /c/Windows -name {tag} 2>/dev/null | head -1; echo never", timeout=3)
        assert result.get("returncode", result.get("exit_code")) == 124
        survivors = _wait_gone(tag)
        assert not survivors, f"orphaned pipeline stage survived timeout: {[p.pid for p in survivors]}"
    finally:
        _kill_all(tag)
        env.cleanup()


def test_registry_kill_reaches_orphans_of_a_yielded_command():
    """A yielded foreground command keeps its job; ProcessRegistry._signal_kill terminates it."""
    from terminal_backends.process_registry import ProcessRegistry

    tag = f"zz_hermes_jobkill_{uuid.uuid4().hex[:8]}"
    proc = _spawn_pipeline(tag)
    try:
        assert getattr(proc, "_hermes_job", None) is not None
        session = types.SimpleNamespace(_pty=None, process=proc, host_start_time=None)
        registry = object.__new__(ProcessRegistry)  # this branch of _signal_kill only reads the session
        try:
            ProcessRegistry._signal_kill(registry, session, False)
        except OSError:
            pass  # the guarded taskkill may refuse without a start time; the job kill already ran
        survivors = _wait_gone(tag)
        assert not survivors, f"registry kill missed MSYS orphans: {[p.pid for p in survivors]}"
    finally:
        _kill_all(tag)


def test_release_drops_the_job_without_killing():
    """Normal completion releases the handle only (no KILL_ON_JOB_CLOSE), so `cmd &` survives."""
    from tests.waiting import wait_until
    from terminal_backends.local import _release_command_job

    tag = f"zz_hermes_jobkill_{uuid.uuid4().hex[:8]}"
    proc = _spawn_pipeline(tag)
    try:
        _release_command_job(proc)
        assert getattr(proc, "_hermes_job", None) is None
        # A kill-on-close job would take the tree down here; this must time out instead.
        with pytest.raises(AssertionError):
            wait_until(lambda: not _alive(tag), timeout=1.0, what="job release killed its processes")
        assert _alive(tag), "releasing the job must not terminate its processes"
    finally:
        _kill_all(tag)
        proc.kill()


# ----- Background jobs (ProcessRegistry.spawn_local) -----

def _sleep_tag():
    """A unique ``sleep`` duration in [20, 30) s: the probe's tag and a bound on any leak's life."""
    return f"2{uuid.uuid4().int % 10}.{uuid.uuid4().int % 10**6:06d}"


def _stages(tag):
    return [p for p in _alive(tag) if p.name().lower() == "sleep.exe"]


def _in_job(pid, job):
    """IsProcessInJob against the command's job; None once the process has exited."""
    import ctypes
    from ctypes import wintypes
    k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    k32.OpenProcess.restype = wintypes.HANDLE
    k32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    k32.IsProcessInJob.argtypes = [wintypes.HANDLE, wintypes.HANDLE, ctypes.POINTER(wintypes.BOOL)]
    k32.CloseHandle.argtypes = [wintypes.HANDLE]
    handle = k32.OpenProcess(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
    if not handle:
        return None
    try:
        member = wintypes.BOOL()
        assert k32.IsProcessInJob(handle, job._handle, ctypes.byref(member)), ctypes.get_last_error()
        return bool(member.value)
    finally:
        k32.CloseHandle(handle)


@pytest.mark.parametrize("stages_before_kill", [1, 3], ids=["still-forking", "established"])
def test_background_kill_reaches_msys_pipeline_stages(stages_before_kill):
    """`process kill` of a background pipeline: taskkill /T alone left the exec'd stages running."""
    from tests.waiting import wait_until
    from terminal_backends.process_registry import ProcessRegistry

    tag = _sleep_tag()
    registry = ProcessRegistry()
    session = registry.spawn_local(f"sleep {tag} | sleep {tag} | sleep {tag}; echo never")
    try:
        job = getattr(session.process, "_hermes_job", None)
        wait_until(lambda: len(_stages(tag)) >= stages_before_kill, timeout=10, what="pipeline stages")
        membership = {p.pid: _in_job(p.pid, job) for p in _alive(tag)} if job else {}
        registry.kill_process(session.id)
        survivors = _wait_gone(tag)
        assert not survivors, f"background kill missed MSYS stages: {[p.pid for p in survivors]}"
        assert job is not None, "background spawn was not contained in a job"
        assert True in membership.values() and False not in membership.values(), membership
    finally:
        _kill_all(tag)


def test_background_completion_releases_the_job_without_killing_what_it_left():
    """A finished job's `server &` is no longer ours: completion drops the handle, never terminates."""
    from tests.waiting import wait_until
    from terminal_backends.process_registry import ProcessRegistry

    tag = _sleep_tag()
    registry = ProcessRegistry()
    session = registry.spawn_local(f"sleep {tag} >/dev/null 2>&1 & echo started")
    try:
        job = getattr(session.process, "_hermes_job", None)
        assert job is not None, "background spawn was not contained in a job"
        wait_until(lambda: registry.poll(session.id).get("status") == "exited", timeout=15, what="job exit")
        assert job._handle is None, "a finished session kept its job handle"
        with pytest.raises(AssertionError):
            wait_until(lambda: not _stages(tag), timeout=1.0, what="job release killed what it left")
        assert _stages(tag), "releasing the job must not terminate its processes"
    finally:
        _kill_all(tag)


# The owner is gateway-like: it sits in the gateway's own kill-on-close job, spawns through the real
# registry (which checkpoints the session to HERMES_HOME), then blocks on stdin until hard-killed.
_OWNER = """
import json, sys
from hermes_cli.process_identity import attach_self_to_kill_on_close_job
attach_self_to_kill_on_close_job()
from terminal_backends.process_registry import ProcessRegistry
session = ProcessRegistry().spawn_local(sys.argv[1])
print(json.dumps({"id": session.id, "pid": session.pid,
                  "job": getattr(session.process, "_hermes_job", None) is not None}), flush=True)
sys.stdin.read()
"""


def test_background_job_outlives_a_crashed_owner_and_readopts_with_the_pid_kill():
    """No KILL_ON_JOB_CLOSE: the owner's hard death leaves the job running for the next gateway,
    which re-adopts it from the checkpoint with no job handle and kills it by identity-checked PID."""
    import psutil
    from tests.waiting import wait_until
    from terminal_backends.process_registry import ProcessRegistry

    tag = _sleep_tag()
    repo = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
    owner = subprocess.Popen([sys.executable, "-c", _OWNER, f"sleep {tag} | sleep {tag}"], cwd=repo,
                             stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True)
    try:
        report = json.loads(owner.stdout.readline())
        assert report["job"], "background spawn was not contained in a job"
        wait_until(lambda: len(_stages(tag)) >= 2, timeout=10, what="pipeline stages")
        psutil.Process(owner.pid).kill()  # TerminateProcess: no cleanup, like a crash
        owner.wait(10)
        with pytest.raises(AssertionError):
            wait_until(lambda: len(_stages(tag)) < 2, timeout=1.5, what="owner death killed the job")
        assert psutil.pid_exists(report["pid"]), "owner death killed the job's shell"

        registry = ProcessRegistry()
        assert registry.recover_from_checkpoint() >= 1
        session = registry.get(report["id"])
        assert session is not None and session.detached and session.process is None
        result = registry.kill_process(session.id)
        assert result.get("status") == "killed", result
        wait_until(lambda: not psutil.pid_exists(report["pid"]), timeout=5, what="re-adopted shell killed")
    finally:
        with contextlib.suppress(Exception):
            owner.kill()
        _kill_all(tag)
