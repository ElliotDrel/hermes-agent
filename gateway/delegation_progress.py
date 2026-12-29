"""Keep a Discord progress message across the gap before a delegated wake."""
from __future__ import annotations

import asyncio
from dataclasses import dataclass
import json
import logging
import time

from gateway.progress_compositor import ProgressCompositor
from tools import async_delegation
from utils.files import atomic_json_write, read_json_or_empty

logger = logging.getLogger(__name__)
_QUIET_SECONDS = 600


@dataclass
class _Wait:
    message: ProgressCompositor
    last_activity: float
    retirement: str = ""
    terminal: bool = False


def _journal(adapter):
    bot = getattr(getattr(getattr(adapter, "_client", None), "user", None), "id", None)
    if isinstance(bot, int):
        return adapter._discord_recovery_store._hermes_home / f"discord-waits-{bot}.json"
    return None


def _save(adapter):
    path = adapter.__dict__.get("_wait_journal")
    if path is None:
        return
    try:
        atomic_json_write(path, {
            mid: [w.message.chat_id, w.message.session_key, sorted(w.message.pending_delegations), w.last_activity,
                  w.retirement, w.terminal]
            for mid, w in (adapter._delegation_returns | adapter._delegation_waits).items()
        }, mode=0o600)
    except OSError:
        logger.warning("Could not checkpoint Discord waits", exc_info=True)


def restore(adapter):
    """Restore only IDs owned by this profile and bot. Never scan channel history."""
    if adapter.__dict__.get("_wait_journal") is not None:
        return
    adapter.__dict__.setdefault("_delegation_returns", {})
    waits = adapter.__dict__.setdefault("_delegation_waits", {})
    path = adapter._wait_journal = _journal(adapter)
    if path is None:
        return
    for mid, entry in read_json_or_empty(path).items():
        if not (mid.isdecimal() and isinstance(entry, list) and len(entry) == 6):
            continue
        chat, key, ids, last, retirement, terminal = entry
        if not (isinstance(chat, str) and isinstance(key, str) and isinstance(last, (float, int))
                and retirement in ("", "quiet", "interrupted") and isinstance(terminal, bool)
                and isinstance(ids, list) and ids and all(isinstance(i, str) and i for i in ids)):
            continue
        msg = ProgressCompositor(adapter, chat, metadata={"non_conversational": True}, session_key=key)
        msg.message_id = mid
        msg.pending_delegations = set(ids)
        # Give recovered completions time to reach the gateway after downtime.
        waits.setdefault(mid, _Wait(msg, time.time(), retirement, terminal))
    if waits:
        _start_monitor(adapter)


def _start_monitor(adapter):
    task = adapter.__dict__.get("_wait_monitor")
    if task is None or task.done():
        task = adapter._wait_monitor = asyncio.create_task(_monitor(adapter))
        tasks = adapter.__dict__.setdefault("_background_tasks", set())
        tasks.add(task)
        task.add_done_callback(tasks.discard)


async def _monitor(adapter):
    while adapter._delegation_waits:
        await asyncio.sleep(15)
        await check_waits(adapter)


def park(ctx, message):
    """Only work dispatched by this turn (or inherited from a sibling wake) owns the ID."""
    if message.handed_off or not message.message_id or not getattr(ctx, "session_id", None):
        return None
    ids = message.pending_delegations | {
        r["delegation_id"] for r in async_delegation.delegation_activity()
        if r.get("session_key") == ctx.session_key and r.get("parent_session_id") == ctx.session_id
        and r["dispatched_at"] >= message.dispatch_floor and r["status"] not in ("cancelled", "interrupted")
    }
    if not ids:
        return None
    adapter = message.adapter
    restore(adapter)
    held = message.successor()
    # A launch can be silent. Only the eventual answer authorizes normal deletion.
    held.delivery_checks = []
    held.pending_delegations = ids
    held.publish_status("\u23f3 Waiting for subagents\u2026")
    adapter._delegation_returns.pop(held.message_id, None)
    adapter._delegation_waits[held.message_id] = _Wait(held, time.time())
    _save(adapter)
    _start_monitor(adapter)
    return held


def reclaim(adapter, key, generation, message_ids):
    restore(adapter)
    waits = adapter.__dict__.get("_delegation_waits")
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
    resumed = None
    for mid, wait in list(waits.items()):
        held = wait.message
        if wait.retirement or held.session_key != key or completed.isdisjoint(held.pending_delegations):
            continue
        if resumed is None:
            returning = waits.pop(mid)
            resumed = held.successor()
            resumed.generation = generation
        else:
            # One grouped answer can cover multiple independently parked messages.
            wait.retirement = "quiet"
        resumed.pending_delegations.update(held.pending_delegations - completed)
    if resumed is not None:
        # During delivery the turn owns the message, but a restart still needs
        # either the remaining siblings or a quiet cleanup of the old status.
        if resumed.pending_delegations:
            returning.message = resumed
        else:
            returning.retirement = "quiet"
        adapter._delegation_returns[resumed.message_id] = returning
        _save(adapter)
    return resumed


def settle_return(adapter, mid, deleted):
    returning = adapter.__dict__.get("_delegation_returns", {}).pop(mid, None)
    if returning is None:
        return
    if not deleted:
        returning.retirement = "quiet"
        adapter._delegation_waits[mid] = returning
        _start_monitor(adapter)
    _save(adapter)


def _retirement(wait, records, now):
    rows = [records.get(i, {}) for i in wait.message.pending_delegations]
    statuses = {r.get("status") for r in rows}
    if statuses <= {"cancelled", "interrupted"}:
        return "quiet"
    # A fast result may already be queued when the launching turn ends. Keep
    # its ID reclaimable, but never report successful work as interrupted.
    if statuses <= {"completed", "error", "failed", "interrupted", "cancelled", "stalled"}:
        wait.terminal = True
    ages = [r["seconds_since_progress"] for r in rows if "seconds_since_progress" in r]
    if ages:
        activity = now - min(ages)
        if activity > wait.last_activity + 0.1:
            wait.last_activity = activity
    if now - wait.last_activity < _QUIET_SECONDS:
        return ""
    return "quiet" if wait.terminal else "interrupted"


async def _attempt(call):
    try:
        return await asyncio.wait_for(call, 10)
    except Exception:
        logger.warning("Discord wait cleanup failed", exc_info=True)
        return None


async def check_waits(adapter):
    waits = adapter._delegation_waits
    records = {r["delegation_id"]: r for r in async_delegation.delegation_activity()}
    for mid, wait in list(waits.items()):
        if waits.get(mid) is not wait:
            continue
        before = (wait.last_activity, wait.terminal)
        if not wait.retirement:
            wait.retirement = _retirement(wait, records, time.time())
            if wait.retirement or before != (wait.last_activity, wait.terminal):
                _save(adapter)
        if not wait.retirement:
            continue
        msg = wait.message
        msg.closed = True
        notify = wait.retirement == "interrupted"
        notice = "Subagent tracking interrupted. No activity confirmed for 10 minutes."
        deleted = await _attempt(adapter.delete_message(msg.chat_id, mid))
        if not deleted:
            # Editing the same ID is safe to retry even after an ambiguous timeout.
            result = await _attempt(adapter.edit_message(
                msg.chat_id, mid, notice if notify else "Finished."))
            if not getattr(result, "success", False):
                continue
        del waits[mid]
        # Commit removal before a non-idempotent send, so restart cannot repeat it.
        _save(adapter)
        if deleted and notify:
            await _attempt(adapter.send(msg.chat_id, notice, metadata={"non_conversational": True}))
