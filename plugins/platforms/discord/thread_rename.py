"""Manual and automatic Discord titles share a single claim per thread."""
from __future__ import annotations

import asyncio
import logging
from contextlib import nullcontext

from gateway.platforms.base import BasePlatformAdapter
from persistence import PersistenceError

logger = logging.getLogger(__name__)


async def rename(args: str, *, source=None, session_id="", platform="") -> str:
    if platform != "discord" or not source or not source.thread_id or source.delivered_via_upstream_relay:
        return "Use /rename in a Discord thread."
    owner = source._transport_adapter_ref
    adapter = owner() if owner else None
    if not isinstance(adapter, BasePlatformAdapter) or not session_id:
        return "No active Discord thread session to rename."
    return await adapter._titles.manual(source, session_id, args.strip())


class ThreadTitles:
    def __init__(self, adapter):
        self.adapter = adapter
        self.claimed: set[int] = set()

    async def _edit(self, tid: int, name: str, expected: str | None) -> bool:
        client = self.adapter._client
        thread = client.get_channel(tid) or await client.fetch_channel(tid)
        if expected is not None and thread.name != expected:
            return False
        if thread.name == name:
            return True
        pin = (self.adapter._semantic_thread_renames.attempt(str(tid), expected, name)
               if expected is not None else nullcontext())
        with pin:
            applied = await thread.edit(name=name, reason="Hermes semantic session title")
            if applied is None or applied.name != name:
                raise ValueError("Unconfirmed Discord thread title")
        return True

    async def automatic(self, tid: int, name: str, expected: str | None) -> bool:
        from discord.errors import DiscordException

        if tid in self.claimed:
            return False
        self.claimed.add(tid)
        try:
            async with asyncio.timeout(20):
                return await self._edit(tid, name, expected)
        except (DiscordException, OSError, RuntimeError, ValueError):
            logger.warning("Automatic title not confirmed for thread %s", tid, exc_info=True)
            return False
        finally:
            self.claimed.remove(tid)

    async def manual(self, source, session_id, name):
        from discord.errors import DiscordException

        tid = int(source.thread_id)
        if tid in self.claimed:
            return "A rename is already in progress for this thread."
        self.claimed.add(tid)
        try:
            async with asyncio.timeout(60):
                current = await self.adapter._client.http.get_channel(tid)
                if current["type"] not in (10, 11, 12):
                    return "Use /rename in a Discord thread."
                request = (f"“{name[:100]}”{' [cutoff]' if len(name) > 100 else ''} ({len(name)}/100)"
                           if name else "Generating new title…")
                notice = f"Current title — “{current['name']}”\n{request}"
                ack = await self.adapter.send(str(tid), notice, metadata={"non_conversational": True})
                if not ack.success:
                    return "Could not acknowledge the rename. Nothing changed."
                if len(name) > 100:
                    return "Thread names must be 1 to 100 characters."
                return await self._rename(source, session_id, name, tid, current["name"])
        except PersistenceError:
            return "Unable to read this session. The thread name was left alone."
        except (DiscordException, OSError, ValueError):
            return "I could not confirm the Discord thread name. The session title was left alone."
        finally:
            self.claimed.remove(tid)

    async def _rename(self, source, session_id, name, tid, original):
        store = await asyncio.to_thread(self.adapter.conversation_store, source)
        expected = await asyncio.to_thread(store.sessions.get, session_id) if store else None
        if not expected or expected.ended_at is not None:
            return "No active session to rename."
        if not name:
            name = await asyncio.to_thread(self.adapter.suggest_session_title, source, session_id)
        if not name or not 1 <= len(name) <= 100:
            return "Could not generate a title. Try /rename with a name of 1 to 100 characters."
        latest = await self.adapter._client.http.get_channel(tid)
        if latest["name"] != original or not await self._edit(tid, name, original):
            return "The thread name changed during the request. Please retry."
        try:
            saved = await asyncio.to_thread(store.sessions.rename_if_current, expected, name)
        except (PersistenceError, ValueError, OSError):
            saved = False
        if not saved:
            return f"Discord confirmed “{name}”, but I could not update the session title."
        return f"Renamed the thread and session to “{name}”."
