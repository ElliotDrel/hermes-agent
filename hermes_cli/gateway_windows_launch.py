"""Start a Windows gateway through its own Scheduled Task when that task is verified and enabled.

A gateway spawned from an agent session is a child of the session's Job Object and dies when the
session closes; one started by ``schtasks /Run`` is outside it. Every other case (no task, Startup
entry, disabled, another home or account, a customised registration, no launcher) spawns directly, as before.
"""

from __future__ import annotations

import logging
import time
from pathlib import Path

from hermes_cli import gateway_runtime_service as service
# Task discovery imports these on first use. ``hermes update`` resumes here after the checkout moved, so
# they must already be loaded then (tests/hermes_cli/test_update_post_swap_imports.py).
from hermes_cli import gateway_runtime_service_identity, service_manager
from hermes_cli.gateway_windows_keepalive import clear_stopped

logger = logging.getLogger(__name__)

VIA_TASK = "Scheduled Task"
VIA_SPAWN = "direct spawn"
_RUN_ATTEMPTS = 2  # ``IgnoreNew`` drops a /Run while the previous launcher is still exiting
_READY_S = 15.0  # /Run returns once queued; wscript and python still have to boot
_UNRESOLVED = object()  # ``task=`` default: the caller has not resolved it yet (``None`` means it did and found none)


class TaskUnreadable(RuntimeError):
    """The task query failed or timed out twice, so whether a verified task exists is unknown."""


def resolve_task(home: Path | None = None) -> service.ExistingService | None:
    """``home``'s verified, enabled task; ``None`` when two reads show anything else."""
    from hermes_cli.gateway_windows import _hermes_home

    for _ in range(2):
        try:
            return service.discover_existing_gateway_service(home or _hermes_home(), deadline=time.monotonic() + 15)
        except TimeoutError:
            failure: str | None = "timed out"
        except service.RuntimeStartError as exc:
            # Not ours to run, or nothing to run (FileNotFoundError: its launcher or schtasks is missing).
            # Retried too: a failed /XML or whoami query has the same reason code as a customised task.
            unusable = exc.reason != "service_manager_unavailable" or isinstance(exc.__cause__, FileNotFoundError)
            failure = None if unusable else exc.detail or exc.reason
    if failure is None:
        return None
    raise TaskUnreadable(f"Could not read the gateway's Scheduled Task ({failure}).")


def require_readable_task() -> None:
    """``restart``'s check before it stops anything. ``SystemExit``: ``gateway restart`` answers a
    ``RuntimeError`` with a stop and a foreground run."""
    try:
        resolve_task()
    except TaskUnreadable as exc:
        raise SystemExit(f"✗ {exc} Nothing was stopped; check Task Scheduler and retry.") from None


def launch_gateway(home: Path | None = None, task=_UNRESOLVED) -> str:
    """Start ``home``'s gateway (default: the active profile's) and return how: ``VIA_TASK`` or ``VIA_SPAWN``.
    A request Windows accepted or timed out on is never followed by a direct spawn that could double it."""
    from hermes_cli import gateway_windows as w

    clear_stopped(home or w._hermes_home())
    scope = {} if home is None else {"home": home}  # the active profile's call shape stays as it was
    if task is _UNRESOLVED:
        try:
            task = resolve_task(home)
        except TaskUnreadable as exc:
            print(f"⚠ {exc} Starting the gateway directly; it may end with this session.")
            task = None
    if task:
        accepted = False
        for _ in range(_RUN_ATTEMPTS):
            code, out, err = w._exec_schtasks(list(task.start_argv[1:]))
            if code not in (0, 124):  # refused: this request cannot have started anything
                logger.warning("schtasks /Run %s failed (code %s): %s", task.start_argv[-1], code, (err or out).strip())
                continue
            accepted = True
            if w._wait_for_gateway_ready(timeout_s=_READY_S, **scope):
                break
        if accepted:
            return VIA_TASK
        print("⚠ Task Scheduler refused to run the gateway task; starting the gateway directly.")
    w._spawn_detached(**scope)
    return VIA_SPAWN
