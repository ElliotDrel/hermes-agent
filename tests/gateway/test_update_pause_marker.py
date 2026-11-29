"""An accepted Windows update pause is not cut short by its own planned-stop marker.

The updater writes its planned-stop marker BEFORE the ``pause-for-update`` request (crash custody: a
pause that dies in between still leaves a stop request on disk). The gateway's marker watcher used to
act on that marker at once, so a pause the gateway had accepted (restart-when-idle: keep serving until
no work is live) was stopped mid-turn. The REAL watcher thread, the REAL control-socket handler and
the REAL restart-when-idle task run here; the markers come from the real writers. Each watcher tick
is stepped by the test, so no cell depends on the clock.
"""

from __future__ import annotations

import asyncio
import json
import os
import subprocess
import sys
import threading
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock

import pytest

from gateway import control_socket, status
from gateway.run_planned_stop import run_planned_stop_watcher
from hermes_cli.update_cmd_windows import _write_update_planned_stop_marker
from tests.gateway.restart_test_helpers import make_restart_runner
from tests.waiting import async_wait_until

_REPO = Path(__file__).resolve().parents[2]


class _SteppedTicks(threading.Event):
    """The watcher's stop event; its poll wait parks the watcher until the test steps one tick."""

    def __init__(self) -> None:
        super().__init__()
        self._go = threading.Semaphore(0)
        self._parked = threading.Semaphore(0)

    def wait(self, timeout=None) -> bool:
        self._parked.release()  # a tick finished
        self._go.acquire(timeout=10)
        return self.is_set()

    def tick_done(self, watcher: threading.Thread) -> None:
        """Return once the watcher parked after its tick; fail if it ended instead (it acted)."""
        while not self._parked.acquire(timeout=0.05):
            assert watcher.is_alive(), "the watcher acted on the marker instead of finishing its tick"

    def step(self, watcher: threading.Thread) -> None:
        self._go.release()
        self.tick_done(watcher)


def _user_stop_from_another_process(pid: int) -> None:
    """A deliberate ``hermes gateway stop``: the real marker writer, run by a different process."""
    code = ("import sys; sys.path.insert(0, sys.argv[1]); from gateway.status import write_planned_stop_marker;"
            "sys.exit(0 if write_planned_stop_marker(int(sys.argv[2])) else 1)")
    subprocess.run([sys.executable, "-c", code, str(_REPO), str(pid)], check=True, timeout=120)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "scenario", ["accepted", "accepted_before_sighting", "never_acked", "user_stop_after_accept", "user_stop_before_accept", "forced"])
async def test_an_accepted_update_pause_owns_its_marker_and_nobody_elses(scenario, monkeypatch):
    """Windows update pause vs. the planned-stop watcher, tick by tick:

    - accepted: the gateway keeps serving and stops only once idle (the marker never cuts the wait),
      whether the watcher sighted the marker before the request was accepted or after.
    - never_acked: the updater died (or the socket never answered) after its marker: the watcher acts.
    - user_stop_after_accept: a deliberate ``hermes gateway stop`` during the pending wait still stops.
    - forced: ``hermes update --force`` stops live work at once and owns no marker.
    """
    marker = status._get_planned_stop_marker_path()
    runner, _adapter = make_restart_runner()
    runner.session_runtime_descriptor = {"runtime_protocol": 1, "state": "ready", "instance_id": "i-1",
                                         "authority_epoch": 1, "served_profiles": []}
    runner.session_ticket_store = MagicMock()
    runner.config.multiplex_profiles = False
    runner._scale_to_zero_status = MagicMock()
    runner.stop = AsyncMock()
    runner._running_agents["agent:main:telegram:dm:1"] = MagicMock()  # a live turn: not idle
    monkeypatch.setattr(control_socket.GatewayControlServer, "start", AsyncMock(return_value=True))
    from gateway.run_bootstrap import _start_gateway_start_control_socket
    server = await _start_gateway_start_control_socket(runner)
    assert server is not None

    def exchange(home, verb, *, params=None, timeout=5):
        line = json.dumps({"protocol": 1, "id": 1, "verb": verb, "params": params})
        answer = json.loads(server.handle_request_line(line.encode()))
        assert answer["ok"] is True, answer
        return answer["result"]

    monkeypatch.setattr(control_socket, "query_gateway_control", exchange)

    async def ask_to_pause(force: bool) -> dict:
        return await asyncio.to_thread(control_socket.pause_gateway_for_update, marker.parent, force=force)

    fired = threading.Event()
    ticks = _SteppedTicks()
    assert _write_update_planned_stop_marker(marker.parent, os.getpid())  # the updater's request, first
    if scenario == "accepted_before_sighting":
        assert (await ask_to_pause(force=False))["pausing"] is True
    watcher = threading.Thread(
        target=run_planned_stop_watcher, daemon=True,
        args=(ticks, runner, asyncio.get_running_loop(), lambda _sig: fired.set()), kwargs={"poll_interval": 0})
    watcher.start()
    try:
        await asyncio.to_thread(ticks.tick_done, watcher)  # the watcher has sighted the updater's marker

        if scenario == "never_acked":
            await asyncio.to_thread(ticks.step, watcher)
            await async_wait_until(fired.is_set, what="the watcher to act on a marker nobody accepted")
            return

        if scenario == "user_stop_before_accept":
            await asyncio.to_thread(_user_stop_from_another_process, os.getpid())

        if scenario != "accepted_before_sighting":
            assert (await ask_to_pause(force=scenario == "forced"))["pausing"] is True
        if scenario == "forced":
            await asyncio.wait_for(runner._restart_task, timeout=10)  # does not wait for the live turn
            runner.stop.assert_awaited_once_with(restart=True, detached_restart=False, service_restart=True)
            assert runner._update_pause_stopper is None
            return

        if scenario == "user_stop_before_accept":
            await asyncio.to_thread(ticks.step, watcher)
            await asyncio.to_thread(ticks.step, watcher)
            await async_wait_until(fired.is_set, what="the watcher to honour a stop written before the ACK")
            return

        for _ in range(3):
            await asyncio.to_thread(ticks.step, watcher)
        assert not fired.is_set(), "the accepted pause's own marker cut its idle wait short"
        assert not runner._restart_task.done()

        if scenario == "user_stop_after_accept":
            await asyncio.to_thread(_user_stop_from_another_process, os.getpid())
            await asyncio.to_thread(ticks.step, watcher)  # sights the user's marker
            await asyncio.to_thread(ticks.step, watcher)  # acts on it: not the update's marker
            await async_wait_until(fired.is_set, what="the watcher to honour a deliberate stop")
            return

        runner.stop.assert_not_awaited()
        runner._running_agents.clear()  # idle at last
        await asyncio.wait_for(runner._restart_task, timeout=10)
        runner.stop.assert_awaited_once_with(restart=True, detached_restart=False, service_restart=True)
    finally:
        ticks.set()
        ticks._go.release()
        await asyncio.to_thread(watcher.join, 10)
        marker.unlink(missing_ok=True)
