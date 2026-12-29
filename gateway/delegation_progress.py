"""Transfer a Discord progress message between a launch and its matching wakes."""
from __future__ import annotations

from dataclasses import dataclass
import json
import time

from gateway.progress_compositor import ProgressCompositor


@dataclass
class _Wait:
    message: ProgressCompositor
    activity: float
    state: str = "waiting"
    claim: ProgressCompositor | None = None  # Only in memory until Discord confirms the answer.

    def available(self):
        if self.claim is not None and self.claim is not self.message:
            # Superseded turns discard their delivery callback.
            runner = getattr(self.message.adapter, "gateway_runner", None)
            if runner and self.claim.generation is not None and not runner._is_session_run_current(
                    self.message.session_key, self.claim.generation):
                self.claim = None
        return self.claim is None


def _save(adapter, waits):
    if bot := getattr(adapter, "_wait_bot", None):
        adapter._discord_recovery_store.save_waits([
            (bot, w.message.message_id, w.message.chat_id, w.message.session_key,
             json.dumps(sorted(w.message.pending_delegations)), w.activity, w.state)
            for w in waits
        ])


def restore(adapter):
    """Only this profile's ledger and this bot's messages. Downtime counts toward expiry."""
    waits = adapter.__dict__.setdefault("_delegation_waits", {})
    if adapter.__dict__.get("_wait_bot"):
        return
    bot = getattr(getattr(getattr(adapter, "_client", None), "user", None), "id", None)
    if not isinstance(bot, int):
        return
    rows = adapter._discord_recovery_store.delegation_waits(bot)
    if rows is None:
        return
    adapter._wait_bot = bot
    for mid, chat, key, children, activity, state in rows:
        if not isinstance(activity, (float, int)) or state not in ("waiting", "done", "notice", "delete"):
            continue
        try:
            ids = json.loads(children)
        except (ValueError, TypeError):
            continue
        if not isinstance(ids, list) or not ids or not all(isinstance(i, str) and i for i in ids):
            continue
        msg = ProgressCompositor(adapter, chat, metadata={"non_conversational": True}, session_key=key)
        msg.message_id = mid
        msg.pending_delegations = set(ids)
        waits.setdefault(mid, _Wait(msg, activity, state))


def track_launch(message, uid=None):
    """Checkpoint as soon as both Discord and the dispatcher have supplied their IDs."""
    if uid:
        message.pending_delegations.add(uid)
    if message.handed_off or not message.message_id or not message.pending_delegations:
        return
    adapter = message.adapter
    restore(adapter)
    wait = adapter._delegation_waits.setdefault(message.message_id, _Wait(message, time.time()))
    if uid and wait.message is not message:
        # A return can launch more work before its own answer has been delivered.
        wait.message.pending_delegations.add(uid)
        wait.state = "waiting"
    _save(adapter, [wait])


def _waiting_message(message):
    held = message.successor()
    # Launches may be silent. The eventual answer owns delivery confirmation.
    held.delivery_checks = []
    held.pending_delegations = message.pending_delegations
    held.publish_status("\u23f3 Waiting for subagents\u2026")
    return held


def park(message):
    if message.handed_off or not message.message_id or not message.pending_delegations:
        return None
    restore(message.adapter)
    held = _waiting_message(message)
    wait = _Wait(held, time.time())
    message.adapter._delegation_waits[held.message_id] = wait
    _save(message.adapter, [wait])
    return held


def reclaim(adapter, key, generation, message_ids):
    restore(adapter)
    waits = adapter._delegation_waits
    if not waits:
        return None
    completed = set()
    for mid in message_ids:
        if not isinstance(mid, str) or not mid.startswith("["):
            continue
        try:
            identity = json.loads(mid)
        except ValueError:
            continue
        if (isinstance(identity, list) and len(identity) == 3 and identity[0] == "async_delegation"
                and isinstance(identity[1], str) and identity[2] == ""):
            completed.add(identity[1])
    matches = [w for w in waits.values() if w.available() and w.state in ("waiting", "done")
               and w.message.session_key == key and not completed.isdisjoint(w.message.pending_delegations)]
    if not matches:
        return None
    resumed = matches[0].message.successor()
    resumed.generation = generation
    # Until delivery, keep every original ID recoverable for a replay or restart.
    for wait in matches:
        resumed.pending_delegations.update(wait.message.pending_delegations - completed)
        wait.claim = resumed
        wait.activity = time.time()
        if wait.message.pending_delegations <= completed:
            wait.state = "done"
    _save(adapter, matches)
    return resumed


def finish_return(message, confirmed=False):
    """Commit the surviving siblings and retired messages together, only after delivery."""
    if message is None:
        return None
    matches = [w for w in getattr(message.adapter, "_delegation_waits", {}).values() if w.claim is message]
    held = None
    for wait in matches:
        wait.claim = None
        if confirmed:
            if wait.message.message_id == message.message_id and message.pending_delegations:
                held = wait.message = _waiting_message(message)
                wait.state = "waiting"
                wait.activity = time.time()
            else:
                wait.state = "delete"
    if confirmed and matches:
        _save(message.adapter, matches)
    return held


def check_waits(adapter):
    """Called by the existing orphan sweep. Keep Discord I/O off the watcher."""
    from gateway.run_turn_bubble_cleanup import _spawn_detached_delete
    from tools.async_delegation import delegation_activity
    changed = []
    for wait in getattr(adapter, "_delegation_waits", {}).values():
        if not wait.available():
            continue
        if wait.state in ("waiting", "done"):
            activity, done = delegation_activity(wait.message.pending_delegations)
            before = wait.activity, wait.state
            wait.activity = max(activity, wait.activity)
            if done:
                wait.state = "done"  # A fast completion can still be queued for a wake.
            # A completion may still be waiting behind an active turn on this route.
            key = wait.message.session_key
            queued = (
                key in getattr(adapter, "_active_sessions", {}) or key in getattr(adapter, "_pending_messages", {})
                or key in getattr(getattr(adapter, "gateway_runner", None), "_running_agents", {}))
            if not queued and time.time() - wait.activity >= 600:
                wait.state = "delete" if wait.state == "done" else "notice"
            if before != (wait.activity, wait.state):
                changed.append(wait)
        if wait.state in ("notice", "delete"):
            wait.claim = wait.message
            _spawn_detached_delete(retire_return(wait), wait.message.session_key)
    if changed:
        _save(adapter, changed)


async def retire_return(wait):
    wait.claim = wait.message
    msg = wait.message
    msg.closed = True
    finished = False
    try:
        if wait.state == "notice":
            result = await msg.adapter.edit_message(
                msg.chat_id, msg.message_id, "Subagent tracking interrupted. No activity confirmed for 10 minutes.")
            finished = result.success or result.error_kind == "not_found"
        else:
            finished = await msg.adapter.delete_message(msg.chat_id, msg.message_id)
    finally:
        wait.claim = None
        if finished:
            msg.adapter._delegation_waits.pop(msg.message_id, None)
            if bot := getattr(msg.adapter, "_wait_bot", None):
                msg.adapter._discord_recovery_store.forget_wait(bot, msg.message_id)
