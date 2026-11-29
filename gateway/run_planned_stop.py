"""The planned-stop marker watcher: Windows has no signal handler, so a marker is how a stop reaches the gateway.

Split out of ``gateway/run.py``; started by ``gateway.run_bootstrap``.
"""

from __future__ import annotations

import asyncio
import logging
import threading

logger = logging.getLogger("gateway.run")


def run_planned_stop_watcher(
    stop_event: threading.Event, runner, loop: asyncio.AbstractEventLoop, shutdown_handler, *,
    poll_interval: float = 0.5) -> None:
    """Poll for the planned-stop marker and trigger graceful shutdown (Windows lacks
    ``add_signal_handler``, so ``hermes gateway stop`` would never drain). Runs everywhere; on POSIX
    the signal handler consumes the marker first and ``_running``/``_draining`` guard re-triggers.

    On Windows, ``asyncio.add_signal_handler`` raises NotImplementedError for SIGTERM/SIGINT, so the
    standard signal-driven shutdown path never runs when ``hermes gateway stop`` signals the gateway. The
    consequence is that the drain loop is skipped — in-flight agent sessions are killed mid-turn and
    ``resume_pending`` is never set, so the next gateway boot has no idea those sessions need to be
    auto-resumed (issue #33778, v0.13.0 session-resume feature broken on native Windows).
    """
    from gateway.status import _get_planned_stop_marker_path, planned_stop_request_for_self
    marker_path = _get_planned_stop_marker_path()
    sighted = None  # identity of the marker seen on the previous tick
    verdict: list[bool] = []  # the loop-side re-check's answer once queued: True fired, False declined
    queued = False

    def _fire_unless_deferred(request: dict) -> None:
        # On the loop: a pause ``_request`` the control socket queued earlier ran first (FIFO).
        fire = not _update_pause_owns(runner, request)
        verdict.append(fire)
        if fire:
            shutdown_handler(None)

    while not stop_event.is_set():
        try:
            if queued:
                if verdict:
                    if verdict.pop():
                        break
                    queued = False  # an update pause took the exit; watch on for a fresh sighting
            elif (
                marker_path.exists()
                and not getattr(runner, "_draining", False)
                and getattr(runner, "_running", False)):
                # A marker may target a PREVIOUS instance that exited before stop() cleaned up;
                # firing on it means an "UNKNOWN" exit and a watchdog crash-loop; probe unlinks stale.
                # A marker existing is NOT sufficient — it may have been written for a PREVIOUS gateway
                # instance (different PID) and left behind because that process exited before the CLI's
                # stop() could clean it up. Firing the handler on a stale/foreign marker drives the gateway
                # into shutdown, then consume_planned_stop_marker_for_self() correctly reports a PID
                # mismatch — but by then we're already stopping, so it's logged as an unexpected "UNKNOWN"
                # exit and the watchdog crash-loops the gateway (issue #34597, a regression from PR #33798
                # which added this watcher without the PID check). Only fire when the marker actually
                # targets us. The probe is non-destructive on a match (the handler does the authoritative
                # consume on the loop thread) and self-heals by unlinking stale/malformed markers so they
                # cannot wedge a freshly booted gateway.
                request = planned_stop_request_for_self()
                seen = None if request is None else (request.get("stopper_pid"), request.get("written_at"))
                if request is None or _update_pause_owns(runner, request):
                    sighted = None
                elif seen != sighted:
                    # The updater writes its marker just BEFORE its pause request (crash custody): act
                    # on a marker only once it has outlived a tick, so that request can be accepted first.
                    sighted = seen
                else:
                    # Same path as a real signal; the handler consumes the marker (validates pid + start_time).
                    queued = True
                    loop.call_soon_threadsafe(_fire_unless_deferred, request)
            else:
                sighted = None
        except Exception as _e:  # health: allow BLE001 -- the watcher thread must outlive any one tick (moved unchanged from run.py)
            logger.debug("Planned-stop watcher tick error: %s", _e)
        stop_event.wait(poll_interval)


def _update_pause_owns(runner, request: dict) -> bool:
    """``request`` is the marker an accepted update pause arrived with: restart-when-idle owns that exit
    and the watcher must not cut its wait short. A later marker from any other stopper (a deliberate
    ``hermes gateway stop``) never is; neither is one with no stopper (older writers)."""
    owner = getattr(runner, "_update_pause_stopper", None)
    return owner is not None and request.get("stopper_pid") == owner
