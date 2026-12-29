"""Keep a Discord progress message across the gap before a delegated wake."""
from __future__ import annotations

import asyncio
from dataclasses import dataclass
import json
import logging
import time

from gateway.progress_compositor import ProgressCompositor
from hermes_constants import get_hermes_home
from tools import async_delegation
from utils.files import atomic_json_write, read_json_or_empty

logger = logging.getLogger(__name__)
_QUIET_SECONDS = 600


@dataclass
class _Wait:
    message: ProgressCompositor
    last_activity: float


def _journal(adapter):
    bot = getattr(getattr(getattr(adapter, "_client", None), "user", None), "id", None)
    if isinstance(bot, int):
        return get_hermes_home() / f"discord-waits-{bot}.json"
    return None


def _save(adapter):
    path = adapter.__dict__.get("_wait_journal")
    if path is None:
        return
    try:
        atomic_json_write(path, {
            mid: [w.message.chat_id, w.message.session_key, sorted(w.message.pending_delegations), w.last_activity]
            for mid, w in adapter._delegation_waits.items()
        }, mode=0o600)
    except OSError:
        logger.warning("Could not checkpoint Discord waits", exc_info=True)


def restore(adapter):
    """Restore only IDs owned by this profile and bot. Never scan channel history."""
    if "_delegation_waits" in adapter.__dict__:
        return
    waits = adapter._delegation_waits = {}
    path = adapter._wait_journal = _journal(adapter)
    if path is None:
        return
    for mid, entry in read_json_or_empty(path).items():
        if not (mid.isdecimal() and isinstance(entry, list) and len(entry) == 4):
            continue
        chat, key, ids, last = entry
        if not (isinstance(chat, str) and isinstance(key, str) and isinstance(last, (float, int))
                and isinstance(ids, list) and all(isinstance(i, str) for i in ids)):
            continue
        msg = ProgressCompositor(adapter, chat, metadata={"non_conversational": True}, session_key=key)
        msg.message_id = mid
        msg.pending_delegations = set(ids)
        waits[mid] = _Wait(msg, last)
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
        if adapter._delegation_waits:
            _save(adapter)


def park(ctx, message):
    """Only work dispatched by this turn (or inherited from a sibling wake) owns the ID."""
    if message.handed_off or not message.message_id or not getattr(ctx, "session_id", None):
        return None
    ids = message.pending_delegations | {
        r["delegation_id"] for r in async_delegation.delegation_activity()
        if r.get("session_key") == ctx.session_key and r.get("parent_session_id") == ctx.session_id
        and r["dispatched_at"] >= message.dispatch_floor and r["status"] != "cancelled"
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
    adapter._delegation_waits[held.message_id] = _Wait(held, time.time())
    _save(adapter)
    _start_monitor(adapter)
    return held


def reclaim(adapter, key, generation, message_ids):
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
    for mid, wait in list(waits.items()):
        held = wait.message
        if held.session_key == key and completed.intersection(held.pending_delegations):
            del waits[mid]
            _save(adapter)
            resumed = held.successor()
            resumed.generation = generation
            resumed.pending_delegations = held.pending_delegations - completed
            return resumed
    return None


async def check_waits(adapter):
    waits = adapter._delegation_waits
    records = {r["delegation_id"]: r for r in async_delegation.delegation_activity()}
    now = time.time()
    for mid, wait in list(waits.items()):
        if waits.get(mid) is not wait:
            continue
        msg = wait.message
        rows = [records.get(i, {}) for i in msg.pending_delegations]
        cancelled = all(r.get("status") == "cancelled" for r in rows)
        ages = [r["seconds_since_progress"] for r in rows if "seconds_since_progress" in r]
        if ages:
            wait.last_activity = now - min(ages)
        if not cancelled and now - wait.last_activity < _QUIET_SECONDS:
            continue
        # Claim before yielding so neither a late result nor a second sweep can notify twice.
        del waits[mid]
        msg.closed = True
        try:
            deleted = await asyncio.wait_for(adapter.delete_message(msg.chat_id, mid), 10)
            notice = "Subagent work interrupted. No activity confirmed for 10 minutes."
            if not deleted:
                # Retire the status in place if Discord refuses deletion. Avoid a second notice.
                result = await asyncio.wait_for(adapter.edit_message(
                    msg.chat_id, mid, "Cancelled." if cancelled else notice), 10)
                if getattr(result, "success", False):
                    continue
            if not cancelled:
                await asyncio.wait_for(adapter.send(
                    msg.chat_id, notice,
                    metadata={"non_conversational": True}), 10)
        except Exception:
            logger.warning("Discord wait cleanup failed", exc_info=True)
        finally:
            _save(adapter)
