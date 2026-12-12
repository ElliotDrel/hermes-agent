import asyncio
import json
import os
import threading
from types import SimpleNamespace
from unittest.mock import MagicMock, call

import pytest

from gateway import control_socket, restart_when_idle, status
from gateway.run import _run_planned_stop_watcher
from hermes_cli import update_cmd, update_cmd_windows


@pytest.mark.platforms("windows")
def test_marker_first_socket_pause_does_not_signal_ordinary_stop(tmp_path, monkeypatch):
    pid = os.getpid()
    marker = tmp_path / ".gateway-planned-stop.json"
    monkeypatch.setattr(status, "_get_planned_stop_marker_path", lambda: marker)
    runner = SimpleNamespace(_running=True, _draining=False)
    loop = MagicMock(spec=asyncio.AbstractEventLoop)
    shutdown = MagicMock()
    on_request = MagicMock()
    stop_event = threading.Event()
    marker_preceded_request = []

    def pause(home):
        marker_preceded_request.append(marker.exists() and on_request.call_args_list == [call(pid)])
        # Run exactly one watcher poll while the socket request is in flight.
        monkeypatch.setattr(stop_event, "wait", lambda timeout: stop_event.set())
        _run_planned_stop_watcher(stop_event, runner, loop, shutdown)
        return {"pid": pid, "pausing": True, "force": False}

    monkeypatch.setattr(control_socket, "pause_gateway_for_update", pause)
    update_cmd_windows._request_socket_pauses(
        [pid], {pid: SimpleNamespace(profile="default", path=tmp_path)}, set(), on_request=on_request
    )
    # Transport failures are handled inside the updater, so assert on what the socket saw after it returns.
    assert marker_preceded_request == [True]
    loop.call_soon_threadsafe.assert_called_once_with(restart_when_idle.request_service_restart, runner)
    # A normal stop must still reach the shutdown handler.
    loop.reset_mock()
    stop_event.clear()
    assert update_cmd_windows._write_update_planned_stop_marker(tmp_path, pid)
    _run_planned_stop_watcher(stop_event, runner, loop, shutdown)
    loop.call_soon_threadsafe.assert_called_once_with(shutdown, None)


@pytest.mark.platforms("windows")
def test_lost_ack_reconciles_before_legacy_marker_fallback(tmp_path, monkeypatch):
    pid = os.getpid()
    marker = tmp_path / ".gateway-planned-stop.json"
    monkeypatch.setattr(status, "_get_planned_stop_marker_path", lambda: marker)
    processes = {pid: SimpleNamespace(profile="default", path=tmp_path)}
    accepted = {"pid": pid, "pausing": True, "force": False}
    pause = MagicMock(side_effect=[None, accepted, None, None])
    monkeypatch.setattr(control_socket, "pause_gateway_for_update", pause)
    _, _, acks = update_cmd_windows._request_socket_pauses([pid], processes, set())
    assert acks == [accepted]
    assert pause.call_args == call(tmp_path, only_if_draining=True)
    assert json.loads(marker.read_text(encoding="utf-8"))["intent"] == "update-pause"
    _, _, acks = update_cmd_windows._request_socket_pauses([pid], processes, set())
    assert not acks
    assert json.loads(marker.read_text(encoding="utf-8"))["intent"] == "stop"


@pytest.mark.platforms("windows")
def test_idle_wait_refuses_an_unverifiable_live_pid(monkeypatch):
    pid = os.getpid()
    born = {pid: status.get_process_start_time(pid)}
    monkeypatch.setattr(status, "get_process_start_time", MagicMock(side_effect=[None, -1]))
    with pytest.raises(RuntimeError, match="identity"):
        update_cmd_windows._wait_for_windows_update_gateway_exit([pid], timeout=None, born=born)


@pytest.mark.platforms("windows")
def test_acknowledged_update_waits_for_idle_and_force_keeps_its_deadline(tmp_path, monkeypatch):
    graceful_pid, old_pid = 10001, 10002
    pids = [graceful_pid, old_pid]
    processes = {
        pid: SimpleNamespace(profile=str(pid), path=tmp_path / str(pid), create_time=100.0) for pid in pids
    }
    monkeypatch.setattr(update_cmd_windows, "_write_update_planned_stop_marker", lambda *a, **kw: True)
    requests = []

    def pause(path, *, force=False, only_if_draining=False):
        pid = int(path.name)
        requests.append((pid, force))
        if pid == graceful_pid:
            return {"pid": pid, "pausing": True, "force": force, "waiting_on": ["active turn"]}
        return None

    monkeypatch.setattr(control_socket, "pause_gateway_for_update", pause)
    main = update_cmd._m()
    monkeypatch.setattr(main, "_venv_launcher_ancestors", lambda mapped: [])
    waits, kills = [], []

    def wait(pids, *, timeout, **kwargs):
        waits.append((set(pids), timeout))
        return set(pids) if timeout is not None else set()

    monkeypatch.setattr(main, "_wait_for_windows_update_gateway_exit", wait)
    monkeypatch.setattr(status, "terminate_pid", lambda pid, **kwargs: kills.append(pid))
    update_cmd_windows._stop_windows_gateways(pids, processes, set(), [], [])
    assert waits[0] == ({graceful_pid}, None)
    assert kills == [old_pid]

    requests.clear()
    waits.clear()
    kills.clear()
    update_cmd_windows._stop_windows_gateways(pids, processes, set(), [], [], mode="force")
    assert requests == [(graceful_pid, True), (old_pid, True)]
    assert len(waits) == 1 and waits[0][1] is not None
    assert kills == pids
