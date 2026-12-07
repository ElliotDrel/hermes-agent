"""An accepted update pause keeps a gateway's live turn; only a stop the user asks for cuts it.

Failure class: the Windows updater writes its planned-stop marker BEFORE it sends ``pause-for-update``
(crash custody: a pause that dies in between still leaves the stop request on disk). The gateway's
marker watcher acted on that marker at once, so a pause the gateway had ACCEPTED (non-forced: restart
when idle) began a planned stop mid-turn, drained ``agent.restart_drain_timeout`` and interrupted the
turn the pause had promised to wait for.

Both cells run the INSTALLED code end to end: a real ``hermes gateway run`` serving the API server
platform on loopback, a turn held open by the loopback provider, and the installed venv python running
the updater's own ``_pause_windows_gateways_for_update`` (marker first, then the socket request).

* accepted: the gateway ACKs the pause while its turn is held. It must outlive its own marker well past
  the drain budget a planned stop would have used, finish the turn, stop by itself once idle, and the
  next launch restarts it once with nothing left owed.
* user stop: during the same accepted wait, a deliberate ``hermes gateway stop`` (another process,
  its own marker) is still honoured by the gateway as a planned stop.

The gateway drains 5 s on a planned stop (config); the pause driver and the user's stop read the same
setting from ``HERMES_RESTART_DRAIN_TIMEOUT`` with longer values, so neither one's own deadline
force-kills the gateway before the gateway's own behaviour decides each cell.
"""

from __future__ import annotations

import json
import secrets
import socket
import subprocess
import threading
import urllib.error
import urllib.request
import uuid
from pathlib import Path

import psutil
import pytest

from tests.e2e.core.windows._helpers import last_user, wait_until
from tests.e2e.core.windows_update._machine import REQUIRES_OPT_IN, fail_with, new_machine
from tests.fakes.fake_llm_provider import FakeLLMServer, Text

pytestmark = [pytest.mark.platforms("windows"), pytest.mark.integration,
              pytest.mark.live_system_guard_bypass, REQUIRES_OPT_IN]

_GATEWAY_DRAIN_S = 5  # agent.restart_drain_timeout: a planned stop interrupts a held turn after this
_SURVIVAL_S = _GATEWAY_DRAIN_S + 20  # the accepted pause must outlive its marker well past that drain
_DRIVER_WAIT_S = "600"  # the pause driver's own drain wait (it force-kills survivors after it)
_USER_STOP_WAIT_S = "30"  # `hermes gateway stop` waits this long (its cap) before a hard kill
_ACKED = "ACKed socket pause"
_PLANNED_STOP = "as a planned gateway stop"
_RESTARTING = "Restarting gateway(s) paused by an interrupted"
_RECORD_STEM = ".hermes-update-paused-gateways"
_REPLY = f"REPLY-{uuid.uuid4().hex[:8]}"

# The installed updater's own pause (marker, socket request, drain wait), behind the bootstrap every launch runs.
_PAUSE = """
import sys
sys.path.insert(0, sys.argv[1])
import hermes_bootstrap
from hermes_cli import update_cmd_windows as w
token = w._pause_windows_gateways_for_update()
print("paused profiles:", sorted((token or {}).get("profiles") or {}), flush=True)
"""


class _Holds:
    """The loopback provider's brain: a prompt carrying a hold id blocks until that hold is released."""

    def __init__(self) -> None:
        self._events: dict[str, tuple[threading.Event, threading.Event]] = {}

    def new(self) -> str:
        hold = f"HOLD-{uuid.uuid4().hex[:8]}"
        self._events[hold] = (threading.Event(), threading.Event())
        return hold

    def holding(self, hold: str) -> threading.Event:
        return self._events[hold][0]

    def release(self, hold: str) -> None:
        self._events[hold][1].set()

    def release_all(self) -> None:
        for _, release in self._events.values():
            release.set()

    def __call__(self, record: dict) -> Text:
        prompt = last_user(record["body"])
        for hold, (holding, release) in list(self._events.items()):
            if hold in prompt and not release.is_set():
                holding.set()
                release.wait(timeout=900)
        return Text(f"The answer is {_REPLY}.")


class _Turn(threading.Thread):
    """One ``POST /v1/chat/completions`` to the gateway's API server, answered whenever it answers."""

    def __init__(self, port: int, key: str, prompt: str) -> None:
        super().__init__(daemon=True)
        self.url, self.key, self.prompt = f"http://127.0.0.1:{port}/v1/chat/completions", key, prompt
        self.status: int | None = None
        self.body = ""

    def run(self) -> None:
        payload = json.dumps({"model": "hermes-agent", "messages": [{"role": "user", "content": self.prompt}]})
        req = urllib.request.Request(self.url, data=payload.encode(), method="POST",
                                     headers={"Content-Type": "application/json", "Authorization": f"Bearer {self.key}"})
        try:
            with urllib.request.urlopen(req, timeout=900) as resp:
                self.status, self.body = resp.status, resp.read().decode("utf-8", "replace")
        except urllib.error.HTTPError as exc:
            self.status, self.body = exc.code, exc.read().decode("utf-8", "replace")
        except (urllib.error.URLError, OSError) as exc:
            self.status, self.body = 0, f"{type(exc).__name__}: {exc}"

    def reply(self) -> str:
        try:
            return json.loads(self.body)["choices"][0]["message"]["content"] or ""
        except (ValueError, KeyError, IndexError, TypeError):
            return ""


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def _api_ready(port: int) -> bool:
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/health", timeout=2) as resp:
            return resp.status == 200
    except (urllib.error.URLError, OSError):
        return False


def _within(pred, timeout: float, what: str) -> bool:
    try:
        wait_until(pred, timeout, what, interval=0.25)
    except AssertionError:
        return False
    return True


def _exits(pid: int, timeout: float) -> bool:
    return _within(lambda: not psutil.pid_exists(pid), timeout, f"gateway pid {pid} to exit")


def _text(path: Path) -> str:
    try:
        return path.read_text(encoding="utf-8-sig", errors="replace")
    except OSError:
        return ""


def _planned_stops(machine) -> int:
    return _text(machine.hermes_home / "logs" / "gateway.log").count(_PLANNED_STOP)


def _owed(machine) -> list[str]:
    return sorted(p.name for p in machine.hermes_home.glob(_RECORD_STEM + "*") if p.suffix in (".json", ".claim"))


def _python(machine) -> Path:
    found = sorted(machine.hermes_home.glob("installs/*/environments/*/venv/Scripts/python.exe"))
    assert found, fail_with(machine, "harness: the install has no venv python")
    return found[0]


def _serving_gateway(machine, port: int, not_pid: int | None = None) -> int:
    pid = int(machine.wait_gateway_running(not_pid=not_pid).get("pid") or 0)
    wait_until(lambda: _api_ready(port), 120, "the gateway's API server /health")
    return pid


def _held_turn(machine, srv_holds: _Holds, port: int, key: str) -> tuple[str, _Turn]:
    hold = srv_holds.new()
    turn = _Turn(port, key, f"Wait for {hold} and then answer.")
    turn.start()
    assert srv_holds.holding(hold).wait(timeout=180), fail_with(
        machine, f"premise: the gateway never sent the held turn to the provider (turn: {turn.status} {turn.body[-500:]})")
    return hold, turn


def _pause(machine, label: str) -> subprocess.Popen:
    """The updater's real pause, run by the installed venv python; waits until the gateway ACKed."""
    proc = machine.spawn_logged([str(_python(machine)), "-u", "-c", _PAUSE, str(machine.install_dir)], label,
                                env_extra={"HERMES_RESTART_DRAIN_TIMEOUT": _DRIVER_WAIT_S})
    log: Path = proc.transcript  # type: ignore[attr-defined]
    _within(lambda: _ACKED in _text(log) or proc.poll() is not None, 300, "the pause to be ACKed")
    return proc


def _accepted(machine, holds: _Holds, port: int, key: str, out: dict) -> None:
    pid = _serving_gateway(machine, port)
    hold, turn = _held_turn(machine, holds, port, key)
    stops_before = _planned_stops(machine)
    pause = _pause(machine, "accepted-pause")
    out["acc_log"] = pause.transcript  # type: ignore[attr-defined]
    out["acc_acked"] = _ACKED in _text(pause.transcript)  # type: ignore[attr-defined]
    # The updater's marker targets this gateway from before the ACK. A planned stop would drain
    # _GATEWAY_DRAIN_S and interrupt the held turn; the accepted pause must not.
    out["acc_cut_short"] = _exits(pid, _SURVIVAL_S)
    out["acc_turn_open"] = turn.is_alive()
    out["acc_planned_stop"] = _planned_stops(machine) - stops_before
    holds.release(hold)
    turn.join(timeout=180)
    out["acc_turn"] = (turn.status, turn.reply(), turn.body[-1500:])
    out["acc_exited_idle"] = _exits(pid, 180)
    _within(lambda: pause.poll() is not None, 120, "the pause driver to finish")
    out["acc_pause_rc"] = pause.poll()
    out["acc_pause_out"] = _text(pause.transcript)  # type: ignore[attr-defined]
    out["acc_launch"] = machine.hermes("gateway", "status", label="after-accepted-pause", timeout=600)
    try:
        out["acc_resumed"] = _serving_gateway(machine, port, not_pid=pid)
    except AssertionError:
        out["acc_resumed"] = None
    out["acc_owed"] = _owed(machine)


def _user_stop(machine, holds: _Holds, port: int, key: str, out: dict) -> None:
    pid = _serving_gateway(machine, port)
    hold, turn = _held_turn(machine, holds, port, key)
    pause = _pause(machine, "pause-before-user-stop")
    out["user_acked"] = _ACKED in _text(pause.transcript)  # type: ignore[attr-defined]
    out["user_alive_after_ack"] = psutil.pid_exists(pid)
    stops_before = _planned_stops(machine)
    out["user_stop"] = machine.hermes("gateway", "stop", label="user-stop-during-pause", timeout=180,
                                      env_extra={"HERMES_RESTART_DRAIN_TIMEOUT": _USER_STOP_WAIT_S})
    out["user_gone"] = _exits(pid, 60)
    out["user_planned_stop"] = _planned_stops(machine) - stops_before
    holds.release(hold)
    turn.join(timeout=60)


@pytest.fixture(scope="module")
def journey(tmp_path_factory):
    out: dict = {}
    holds = _Holds()
    key = secrets.token_urlsafe(32)  # this runner's own API server key, made up here
    port = _free_port()
    with FakeLLMServer(holds) as srv:
        machine = new_machine(tmp_path_factory.mktemp("lw"), srv.base_url, label="lw", system_git=True)
        out["machine"] = machine
        # install.ps1 keeps an existing config.yaml/.env: the user's API server platform on loopback.
        with (machine.hermes_home / "config.yaml").open("a", encoding="utf-8") as fh:
            fh.write(f"platforms:\n  api_server:\n    enabled: true\n    extra:\n      host: 127.0.0.1\n      port: {port}\n")
        with (machine.hermes_home / ".env").open("a", encoding="utf-8") as fh:
            fh.write(f"API_SERVER_KEY={key}\n")
        try:
            install = machine.install()
            assert install.returncode == 0, fail_with(machine, f"install.ps1 exited {install.returncode}", install)
            drain = machine.hermes("config", "set", "agent.restart_drain_timeout", str(_GATEWAY_DRAIN_S),
                                   label="gateway-drain")
            assert drain.returncode == 0, fail_with(machine, "harness: could not set the gateway's drain", drain)
            with machine.gateway_phase():
                machine.spawn_gateway()
                for cell in (_accepted, _user_stop):
                    try:
                        cell(machine, holds, port, key, out)
                    except Exception as exc:  # one broken cell must not hide the other's verdict
                        out[f"{cell.__name__}_error"] = f"{type(exc).__name__}: {exc}"
                    holds.release_all()
                    if cell is _accepted and not out.get("acc_resumed"):
                        machine.kill_owned()
                        (machine.hermes_home / "gateway_state.json").unlink(missing_ok=True)
                        machine.spawn_gateway()
                machine.kill_owned()
            yield out
        finally:
            holds.release_all()
            machine.teardown()


def _no_error(journey, cell: str) -> None:
    error = journey.get(f"_{cell}_error")
    assert error is None, fail_with(journey["machine"], f"harness: cell {cell} broke: {error}")


def test_an_accepted_pause_keeps_the_live_turn_and_stops_when_idle(journey) -> None:
    _no_error(journey, "accepted")
    m, out = journey["machine"], journey["acc_pause_out"]
    assert journey["acc_acked"], fail_with(m, f"premise: the gateway never ACKed the update pause\n{out}")
    assert not journey["acc_cut_short"] and journey["acc_turn_open"], fail_with(
        m, f"an accepted update pause was cut short by its own planned-stop marker: the gateway stopped "
           f"while its turn was live (planned stops logged: {journey['acc_planned_stop']})\n{out}")
    assert journey["acc_planned_stop"] == 0, fail_with(
        m, f"the gateway began a planned stop on the marker of the pause it had accepted\n{out}")
    status, reply, body = journey["acc_turn"]
    assert status == 200 and _REPLY in reply, fail_with(
        m, f"the turn the accepted pause waited for did not finish (HTTP {status}): {body}")
    # Observed while the driver still waits (_DRIVER_WAIT_S): only the gateway itself can have ended it.
    assert journey["acc_exited_idle"] and journey["acc_pause_rc"] == 0, fail_with(
        m, f"the gateway did not stop by itself once idle (exited={journey['acc_exited_idle']}, "
           f"pause rc={journey['acc_pause_rc']})\n{out}")
    launch = journey["acc_launch"]
    assert launch.stdout.count(_RESTARTING) == 1 and journey["acc_resumed"], fail_with(
        m, "the gateway paused for the update was not restarted once by the next launch", launch)
    assert journey["acc_owed"] == [], fail_with(m, f"a resumed pause is still owed: {journey['acc_owed']}", launch)


def test_a_user_stop_during_an_accepted_pause_still_stops_the_gateway(journey) -> None:
    _no_error(journey, "user_stop")
    m, stop = journey["machine"], journey["user_stop"]
    assert journey["user_acked"] and journey["user_alive_after_ack"], fail_with(
        m, "premise: no accepted pause with a live turn before the user's stop")
    assert journey["user_gone"] and journey["user_planned_stop"] >= 1, fail_with(
        m, f"a deliberate `hermes gateway stop` during an accepted update pause was not honoured as a planned "
           f"stop (gateway gone={journey['user_gone']}, planned stops logged={journey['user_planned_stop']})", stop)
