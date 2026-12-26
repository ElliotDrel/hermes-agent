"""Session heartbeats — recurring re-entry prompts for the current session.

Session-scoped and in-process (CLI or gateway must be running); durable cross-process scheduling stays
``hermes cron``. Invariants (mirrors goals.py): injection is a plain user message — no system-prompt
mutation or toolset swap, so prompt caching stays intact — and a real user message always wins:
heartbeats only fire into an idle session with an empty input queue."""

from __future__ import annotations

import contextvars
import json
import logging
import re
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict, dataclass
from functools import cache
from time import monotonic
from typing import Any, Optional

logger = logging.getLogger(__name__)

MIN_INTERVAL_SECONDS = 60  # floor: re-entering more often than once a minute is a busy-loop, not a heartbeat
POLL_SECONDS = 5.0  # how often drivers poll for due heartbeats; not user-facing

HEARTBEAT_PROMPT_TEMPLATE = (
    "[Heartbeat — recurring instruction, fires every {interval}]\n{prompt}\n\n"
    "If there is nothing meaningful to do or report for this instruction "
    "right now, reply briefly that nothing has changed and stop — do not invent work."
)

_INTERVAL_RE = re.compile(
    r"^\s*(?:every\s+)?(\d+(?:\.\d+)?)\s*(s|sec|secs|seconds?|m|min|mins|minutes?|h|hr|hrs|hours?|d|days?)\s*$", re.IGNORECASE)

_UNIT_SECONDS = {
    **dict.fromkeys(("s", "sec", "secs", "second", "seconds"), 1),
    **dict.fromkeys(("m", "min", "mins", "minute", "minutes"), 60),
    **dict.fromkeys(("h", "hr", "hrs", "hour", "hours"), 3600),
    **dict.fromkeys(("d", "day", "days"), 86400),
}

# field -> (coercer, default used when the stored value is missing/falsy)
_STATE_FIELDS = {
    "gate": (str, ""), "prompt": (str, ""), "interval_seconds": (int, 0), "status": (str, "active"),
    "created_at": (float, 0.0), "last_fired_at": (float, 0.0), "fire_count": (int, 0),
}


def parse_interval(text: str) -> Optional[int]:
    """Parse ``10m`` / ``every 2h`` / ``every 90 minutes`` into seconds.

    None when not an interval; below ``MIN_INTERVAL_SECONDS`` returns -1 so callers can tell "too small" apart.
    """
    m = _INTERVAL_RE.match(text) if text else None
    if not m:
        return None
    seconds = int(float(m.group(1)) * _UNIT_SECONDS[m.group(2).lower()])
    return -1 if seconds < MIN_INTERVAL_SECONDS else seconds


def parse_heartbeat_args(args: str) -> tuple[Optional[int], str, str]:
    """Parse ``[every] <interval> [--gate <script>] <prompt>`` into (interval, prompt, gate)
    without tokenizing the prompt text."""
    fields = args.split(None, 1)
    if fields and fields[0].lower() == "every":
        fields = fields[1].split(None, 1) if len(fields) == 2 else []
    interval = parse_interval(fields[0]) if fields else None
    prompt = fields[1] if len(fields) == 2 else ""
    parts = prompt.split(None, 2)
    if parts and parts[0] == "--gate":
        if len(parts) < 3:
            return None, "", ""
        return interval, parts[2], parts[1]
    return interval, prompt, ""


_GATE_TIMEOUT_SECONDS = 10
_GATE_FAILURE = "[Heartbeat gate failed or timed out. Continuing without script output.]"


@cache
def _gate_executor() -> ThreadPoolExecutor:
    """Slow scripts must not occupy the default executor the gateway's routing shares."""
    return ThreadPoolExecutor(max_workers=4, thread_name_prefix="heartbeat-gate")


def _gate_context(script: str) -> Optional[str]:
    """Text to append to the tick's prompt, or None when the script says to skip it. Fails open: the chat
    gets a fixed note, the log gets the runner's reason. The script's own output can hold private data
    and warnings end up in shared logs, so it is logged at debug only."""
    try:
        # Lazy: keeps the scheduler out of every CLI startup.
        from cron.scheduler_script import _run_job_script
        from cron.scheduler_prompt import _MAX_CONTEXT_CHARS, _parse_wake_gate
        from cron.prompt_scan import _scan_cron_skill_assembled

        ok, output = _run_job_script(script, timeout_cap=_GATE_TIMEOUT_SECONDS)
        if not ok:
            logger.warning("Heartbeat gate %s failed: %s", script, output.partition("\n")[0])
            logger.debug("Heartbeat gate %s output: %s", script, output)
            return _GATE_FAILURE
        if not _parse_wake_gate(output):
            return None
        cleaned, error = _scan_cron_skill_assembled(output[:_MAX_CONTEXT_CHARS])
        if error:
            logger.warning("Heartbeat gate %s output was blocked: %s", script, error)
            return _GATE_FAILURE
        return cleaned
    except Exception:  # health: allow BLE001 -- fail open; the chat never sees paths or diagnostics
        logger.warning("Heartbeat gate %s could not run", script, exc_info=True)
        return _GATE_FAILURE


@dataclass(frozen=True)
class GateResult:
    """One finished script check, bound to the exact schedule it ran for."""

    schedule: str
    context: Optional[str]
    completed_at: float


def format_interval(seconds: int) -> str:
    """Human-readable interval (``600`` → ``10m``)."""
    seconds = int(seconds)
    units = ((86400, "d"), (3600, "h"), (60, "m"))
    return next((f"{seconds // unit}{suffix}" for unit, suffix in units if seconds % unit == 0), f"{seconds}s")


@dataclass
class HeartbeatState:
    """Serializable per-session heartbeat."""

    prompt: str
    interval_seconds: int
    status: str = "active"          # active | paused | cleared
    created_at: float = 0.0
    last_fired_at: float = 0.0
    fire_count: int = 0
    gate: str = ""                  # script under HERMES_HOME/scripts; gateway polls only (see HeartbeatManager)

    def to_json(self) -> str:
        fields = asdict(self)
        if not self.gate:
            del fields["gate"]  # keep ungated rows byte-identical to the pre-gate format
        return json.dumps(fields, ensure_ascii=False)

    @classmethod
    def from_json(cls, raw: str) -> HeartbeatState:
        data = json.loads(raw)
        return cls(**{name: coerce(data.get(name) or default) for name, (coerce, default) in _STATE_FIELDS.items()})

    def is_due(self, now: Optional[float] = None) -> bool:
        if self.status != "active" or not self.prompt or self.interval_seconds <= 0:
            return False
        return (time.time() if now is None else now) - (self.last_fired_at or self.created_at) >= self.interval_seconds

    def render_prompt(self) -> str:
        return HEARTBEAT_PROMPT_TEMPLATE.format(interval=format_interval(self.interval_seconds), prompt=self.prompt)


def _get_session_db() -> Optional[Any]:
    """Persistence goes through the goals module's per-HERMES_HOME cached SessionDB (one shared connection)."""
    try:
        from hermes_cli.goals import _get_session_db as _goals_db
        return _goals_db()
    except Exception as exc:  # pragma: no cover
        logger.debug("HeartbeatManager: SessionDB bootstrap failed (%s)", exc)
        return None


_META_PREFIX = "heartbeat:"
_CLAIM_LOCK = threading.Lock()  # every driver of a session's heartbeat runs in its owning gateway process


def load_heartbeat(session_id: str) -> Optional[HeartbeatState]:
    db = _get_session_db() if session_id else None
    if db is None:
        return None
    try:
        raw = db.get_meta(_META_PREFIX + session_id)
    except Exception as exc:
        logger.debug("HeartbeatManager: get_meta failed: %s", exc)
        return None
    try:
        state = HeartbeatState.from_json(raw) if raw else None
    except Exception as exc:
        logger.warning("HeartbeatManager: could not parse stored heartbeat for %s: %s", session_id, exc)
        return None
    return None if state is None or state.status == "cleared" else state


def store_has_active_heartbeat(db: Any) -> bool:
    """True when *db* holds an ACTIVE ``heartbeat:*`` row — or one that cannot be parsed (unknown, so
    the caller keeps its full sweep). ``clear``/``pause`` keep their rows (status ``cleared``/``paused``),
    so key existence alone is not "active". Read errors propagate: "unavailable" is the caller's call."""
    for _key, raw in db.list_meta_prefix(_META_PREFIX):
        try:
            if HeartbeatState.from_json(raw).status == "active":
                return True
        except Exception:
            return True
    return False


def save_heartbeat(session_id: str, state: HeartbeatState) -> None:
    if not session_id:
        return
    db = _get_session_db()
    if db is None:
        from hermes_cli.goals import _warn_dropped_write
        _warn_dropped_write("HeartbeatManager", "heartbeat", session_id)
        return
    try:
        db.set_meta(_META_PREFIX + session_id, state.to_json())
    except Exception as exc:
        logger.debug("HeartbeatManager: set_meta failed: %s", exc)


class HeartbeatManager:
    """Per-session heartbeat state + due-tick decisions; the surface CLI + gateway talk to.

    Drivers (CLI thread / gateway task) call :meth:`due_prompt` on a poll cadence while the session is
    idle; a non-None return is the user-role message to inject.
    """

    def __init__(self, session_id: str):
        self.session_id = session_id
        self._state: Optional[HeartbeatState] = load_heartbeat(session_id)
        self._last_claim: Optional[tuple[float, int]] = None  # (last_fired_at, fire_count) before the last due_prompt

    @property
    def state(self) -> Optional[HeartbeatState]:
        return self._state

    def has_heartbeat(self) -> bool:
        return self._state is not None and self._state.status in {"active", "paused"}

    def is_active(self) -> bool:
        return self._state is not None and self._state.status == "active"

    def status_line(self) -> str:
        s = self._state
        if s is None:
            return "No heartbeat. Set one with /heartbeat every <interval> <prompt>."
        every = format_interval(s.interval_seconds)
        if s.gate:
            every += f", gate {s.gate}"
        fired = f", fired {s.fire_count}×" if s.fire_count else ""
        if s.status == "active":
            next_in = max(0, int((s.last_fired_at or s.created_at) + s.interval_seconds - time.time()))
            return f"♥ Heartbeat (every {every}, next in ~{next_in}s{fired}): {s.prompt}"
        icon = "⏸ " if s.status == "paused" else ""
        return f"{icon}Heartbeat ({s.status}, every {every}{fired}): {s.prompt}"

    def set(self, prompt: str, interval_seconds: int) -> HeartbeatState:
        return self.set_gated(prompt, interval_seconds, "")

    def set_gated(self, prompt: str, interval_seconds: int, gate: str) -> HeartbeatState:
        """``set`` plus a gate script. Deliberately not in ``session_viewer_automation``'s call table:
        only the gateway's admin-checked ``/heartbeat`` handler may attach a script."""
        prompt = (prompt or "").strip()
        if not prompt:
            raise ValueError("heartbeat prompt is empty")
        interval_seconds = int(interval_seconds)
        if interval_seconds < MIN_INTERVAL_SECONDS:
            raise ValueError(f"interval must be at least {MIN_INTERVAL_SECONDS}s")
        with _CLAIM_LOCK:  # a replacement landing inside a claim's reread-then-write would be overwritten
            self._state = HeartbeatState(prompt=prompt, interval_seconds=interval_seconds, status="active",
                                         created_at=time.time(), gate=gate)
            save_heartbeat(self.session_id, self._state)
            return self._state

    def _set_status(self, status: str, *, reanchor: bool = False) -> Optional[HeartbeatState]:
        if not self._state:
            return None
        with _CLAIM_LOCK:  # a stop landing inside a claim's reread-then-write would be overwritten by it
            self._state.status = status
            if reanchor:
                self._state.last_fired_at = time.time()
            save_heartbeat(self.session_id, self._state)
        return self._state

    def pause(self) -> Optional[HeartbeatState]:
        return self._set_status("paused")

    def resume(self) -> Optional[HeartbeatState]:
        # Re-anchor so resuming doesn't instantly fire a stale tick.
        return self._set_status("active", reanchor=True)

    def clear(self) -> bool:
        cleared = self._set_status("cleared") is not None
        self._state = None
        return cleared

    def due_prompt(self, now: Optional[float] = None) -> Optional[str]:
        """Return the injection prompt if the heartbeat is due, else None.

        The fire is recorded immediately (before the turn runs) so overlapping polls or a long turn can never
        double-fire the same tick. Missed ticks coalesce: the anchor resets to NOW, not the theoretical
        schedule.
        """
        with _CLAIM_LOCK:
            s = self._state
            if s is None or not s.is_due(now):
                return None
            # Compare-and-set on the stored row: the gateway poller and a viewer's due_prompt RPC each hold
            # their own manager over it, and only one may take the tick. A row cleared or paused since is lost too.
            # A gated row is never taken here: only the gateway poller runs the script (``poll_due_prompt``).
            stored = load_heartbeat(self.session_id)
            if stored is None or stored.status != "active" or stored.gate or s.gate or (
                    stored.last_fired_at, stored.fire_count) != (s.last_fired_at, s.fire_count):
                self._state = stored
                return None
            self._last_claim = (s.last_fired_at, s.fire_count)
            s.last_fired_at = now if now is not None else time.time()
            s.fire_count += 1
            save_heartbeat(self.session_id, s)
            return s.render_prompt()

    def poll_due_prompt(self, owner, key, loop, now: Optional[float] = None) -> Optional[str]:
        """The gateway poller's ``due_prompt``: a gated schedule runs its script off the event loop
        and claims on a later poll once the result is in (None until then).

        ``owner`` holds the pending check for ``key`` (the route), at most one at a time.
        """
        s = self._state
        if s is None or not s.gate:
            return self.due_prompt(now)
        from agent.estop import check_paused
        if not s.is_due(now) or check_paused("heartbeat", logger):
            return None  # `hermes pause` holds the script too; the tick stays due until `hermes resume`
        pending = vars(owner).setdefault("_heartbeat_gates", {})
        task = pending.get(key)
        if task is None:
            pending[key] = loop.run_in_executor(_gate_executor(), contextvars.copy_context().run, self._check_gate, s)
            return None
        if not task.done():
            return None
        del pending[key]
        return None if task.cancelled() else self._claim_gated(task.result(), now)

    def _check_gate(self, state: HeartbeatState) -> GateResult:
        return GateResult(state.to_json(), _gate_context(state.gate), monotonic())

    def _claim_gated(self, gate: GateResult, now: Optional[float]) -> Optional[str]:
        """Spend the tick a finished check was for. A skip spends it silently (no refund: nothing ran)."""
        with _CLAIM_LOCK:
            s = self._state = load_heartbeat(self.session_id)
            # The check ran for one exact schedule; a replacement, pause or stale result must not spend this one.
            if (s is None or not s.gate or not s.is_due(now) or gate.schedule != s.to_json()
                    or monotonic() - gate.completed_at > 2 * POLL_SECONDS):
                return None
            self._last_claim = None if gate.context is None else (s.last_fired_at, s.fire_count)
            s.last_fired_at = now if now is not None else time.time()
            s.fire_count += 1
            save_heartbeat(self.session_id, s)
            if gate.context is None:
                return None
            return s.render_prompt() + ("\n\n" + gate.context if gate.context else "")

    def abandon_fire(self) -> bool:
        """Rewind the fire recorded by the last :meth:`due_prompt` whose turn never started, so the tick stays
        due for the next poll instead of being silently consumed. Mirrors ``LoopManager.abandon_tick``. Skipped
        (False) when the persisted state moved on — a pause/resume/clear that landed in between wins."""
        claim, s = self._last_claim, self._state
        if claim is None or s is None:
            return False
        current = load_heartbeat(self.session_id)
        if current is None or current.status != "active" or (current.last_fired_at, current.fire_count) != (
                s.last_fired_at, s.fire_count):
            return False
        s.last_fired_at, s.fire_count = claim
        self._last_claim = None
        save_heartbeat(self.session_id, s)
        return True


def migrate_heartbeat_to_session(old_session_id: str, new_session_id: str) -> bool:
    """Carry a heartbeat across a compression session rotation (copy to child, archive parent, never raise).

    Same shape as ``goals.migrate_goal_to_session``.
    """
    if not old_session_id or not new_session_id or old_session_id == new_session_id:
        return False
    try:
        state = load_heartbeat(old_session_id)
        if state is None or load_heartbeat(new_session_id) is not None:
            return False
        save_heartbeat(new_session_id, state)
        state.status = "cleared"
        save_heartbeat(old_session_id, state)
        return True
    except Exception as exc:  # pragma: no cover - defensive
        logger.debug("HeartbeatManager: migration failed: %s", exc)
        return False


__all__ = [
    "HEARTBEAT_PROMPT_TEMPLATE",
    "MIN_INTERVAL_SECONDS",
    "POLL_SECONDS",
    "HeartbeatManager",
    "HeartbeatState",
    "format_interval",
    "load_heartbeat",
    "migrate_heartbeat_to_session",
    "parse_heartbeat_args",
    "parse_interval",
    "save_heartbeat",
]
