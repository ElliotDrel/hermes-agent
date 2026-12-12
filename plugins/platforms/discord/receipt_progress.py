"""One Discord post per active route. The ingress holder and SQLite own dispatch."""
from __future__ import annotations

import asyncio
import logging
import time
from dataclasses import replace
from typing import Literal

from gateway.platforms.event import Batch, BatchPhase, DeliveryVerdict, MessageEvent, Receipt, TurnPresentation
from plugins.platforms.discord.progress_render import Activity, keycap, render

logger = logging.getLogger(__name__)
_WAITING = (BatchPhase.OPEN, BatchPhase.SEALED, BatchPhase.QUEUED)


def preview(event: MessageEvent, attachments) -> Receipt:
    source = event.source
    assert event.message_id is not None
    channel = source.parent_chat_id if source.auto_thread_created and source.parent_chat_id else source.chat_id
    name = event.text or (f"📎 {attachments[0].filename}" if attachments else event.message_id)
    return Receipt(event.message_id, channel, name)


class Displays:
    def __init__(self, adapter):
        self.adapter = adapter
        self.routes: dict[str, Card] = {}

    async def before_download(self, turn):
        # Await the actual POST, not just task scheduling. A Discord outage must not block intake.
        from aiohttp import ClientError
        from discord.errors import DiscordException
        card = turn.card
        try:
            async with asyncio.timeout(2):
                if self.adapter.config.typing_indicator:
                    await asyncio.gather(card.published.wait(), self.adapter._client.http.send_typing(int(card.chat)))
                else:
                    await card.published.wait()
        except (ClientError, DiscordException, OSError):
            logger.debug("Pre-download acknowledgement unavailable", exc_info=True)

    def open(self, route, event, member, mode: Literal["busy", "idle"]):
        card = self.routes.get(route)
        if card is None:
            card = self.routes[route] = Card(self, event.source)
        return card.attach(Batch(route, (member,)), mode)


class Working(TurnPresentation):
    def __init__(self, card: Card, batch: Batch):
        self.card, self.batch = card, batch
        self.started = time.monotonic()
        self.log: list[Activity] = []
        self.status = "Starting"
        self.counters = "0 iterations"
        self.transition = asyncio.Event()

    def _notify(self):
        self.transition.set()
        self.transition = asyncio.Event()
        self.card.changed.set()

    def receive(self, member):
        self.batch = replace(self.batch, members=(*self.batch.members, member))
        self._notify()
        self.card.ensure_publisher()
        self.card.mark(self, member)

    def seal(self):
        self.batch = replace(self.batch, phase=BatchPhase.SEALED)
        self._notify()

    def queued(self, seq):
        self.batch = replace(self.batch, phase=BatchPhase.QUEUED, seq=seq)
        self._notify()

    def start(self):
        if self.batch.phase in (BatchPhase.DROPPED, BatchPhase.SETTLED):
            return
        self.started = time.monotonic()
        self.batch = replace(self.batch, phase=BatchPhase.RUNNING)
        self.card.active = self
        self._notify()

    def awaiting_delivery(self):
        self.batch = replace(self.batch, phase=BatchPhase.AWAITING_DELIVERY)
        self._notify()

    def step(self, iteration, tokens, threshold):
        if self.batch.phase != BatchPhase.RUNNING or self.card.active is not self:
            return
        self.counters = f"{iteration} iterations"
        if tokens:
            self.counters += f" · {tokens:,} tokens"
            if threshold:
                self.counters += f" ({tokens / threshold:.0%})"
        self.status = "Thinking"
        self.card.changed.set()

    def join(self, event):
        self.activity("Steering accepted")
        if event.presentation and event.presentation is not self:
            self.batch = replace(self.batch, members=self.batch.members + event.presentation.batch.members)
            event.presentation.drop()
            self.card.spawn(asyncio.to_thread(self.card.adapter._record_members, event, "processing"))

    def activity(self, text):
        self._append(Activity("message", text))

    def tool(self, text):
        self._append(Activity("tool", " ".join(text.split())))

    def _append(self, entry):
        if self.card.active is self and self.batch.phase == BatchPhase.RUNNING:
            self.log.append(entry)
            self.status = entry.text[:80]
            self.card.changed.set()

    def drop(self, message_id=None):
        if self.batch.phase in (BatchPhase.DROPPED, BatchPhase.SETTLED):
            return
        keep = tuple(m for m in self.batch.members if message_id and message_id != m.message_id)
        if keep:
            self.batch = replace(self.batch, members=keep)
            self._notify()
        else:
            self.batch = replace(self.batch, phase=BatchPhase.DROPPED)
            self._notify()
            self.card.release(self)

    def cancel(self, event):
        # A stopped batch must stay stopped when Discord backfills on the next connection.
        cancelled = replace(event, member_ids=tuple(m.message_id for m in self.batch.members))
        self.card.spawn(asyncio.to_thread(self.card.adapter._record_members, cancelled, "unconfirmed"))
        self.drop()

    def finish(self, verdict):
        if self.batch.phase not in (BatchPhase.SETTLED, BatchPhase.DROPPED):
            self.batch = replace(self.batch, phase=BatchPhase.SETTLED)
            self._notify()
            self.card.retain |= verdict != DeliveryVerdict.DELIVERED
            self.card.release(self)


class Card:
    def __init__(self, owner, source):
        self.owner, self.adapter = owner, owner.adapter
        self.guild, self.chat = source.guild_id or "@me", source.chat_id
        self.turns: dict[Working, None] = {}
        self.active: Working | None = None
        self.changed = asyncio.Event()
        self.published = asyncio.Event()
        self.publisher = None
        self.retain = False

    def spawn(self, coro):
        task = asyncio.create_task(coro)
        self.adapter._background_tasks.add(task)
        task.add_done_callback(self.adapter._background_tasks.discard)
        return task

    def attach(self, batch, mode):
        if mode == "busy":
            waiting = (t.batch.number for t in self.turns if t.batch.phase in _WAITING)
            batch = replace(batch, number=max(waiting, default=0) + 1)
        turn = Working(self, batch)
        self.turns[turn] = None
        if not self.active:
            self.active = turn
        self.ensure_publisher()
        self.mark(turn, batch.members[0])
        self.changed.set()
        return turn

    def ensure_publisher(self):
        if self.publisher is None or self.publisher.done():
            self.published.clear()
            self.publisher = self.spawn(self._publish())

    def release(self, turn):
        self.turns.pop(turn, None)
        if self.active is turn:
            self.active = next(iter(self.turns), None)
        if not self.turns:
            self.owner.routes.pop(turn.batch.route, None)
        self.changed.set()

    def mark(self, turn, member):
        if turn.batch.number and self.adapter._reactions_enabled():
            self.spawn(self._marks(turn, member))

    async def _marks(self, turn, member):
        marks = set()
        message = await self.adapter._partial_message(member.channel_id, member.message_id)
        if message is None:
            return
        while True:
            batch = turn.batch
            waiting = member in batch.members and batch.phase in _WAITING
            wanted = {keycap(batch.number)} - {""} if waiting else set()
            if waiting and batch.phase == BatchPhase.OPEN:
                wanted.add("⏳")
            try:
                for emoji in sorted(wanted - marks, key=lambda mark: mark != "⏳"):
                    if await asyncio.wait_for(self.adapter._add_reaction(message, emoji), 10):
                        marks.add(emoji)
                for emoji in marks - wanted:
                    if await asyncio.wait_for(self.adapter._remove_reaction(message, emoji), 10):
                        marks.remove(emoji)
            except TimeoutError:
                logger.warning("Reaction change timed out for %s", member.message_id)
            if not waiting:
                return
            if turn.batch is batch:
                await turn.transition.wait()

    def body(self):
        active = self.active
        assert active is not None
        waiting = (t.batch for t in self.turns if t is not active and t.batch.phase in _WAITING)
        # Stable sort leaves reservations in receipt order behind the durable FIFO.
        queue = tuple(sorted(waiting, key=lambda batch: batch.seq if batch.seq is not None else float("inf")))
        minutes = int((time.monotonic() - active.started) / 60)
        return render(active.batch, queue, self.guild, f"{minutes}m · {active.counters} · {active.status}", active.log)

    async def _publish(self):
        if not self.active:
            return
        try:
            body = self.body()
            try:
                async with asyncio.timeout(60):
                    post = await self.adapter.send(self.chat, body, metadata={"non_conversational": True})
            finally:
                self.published.set()
            if not post.success or not post.message_id:
                return
            await self._refresh(post.message_id, body)
            if not self.retain:
                async with asyncio.timeout(25):
                    for _ in range(2):
                        if await self.adapter.delete_message(self.chat, post.message_id):
                            break
        except TimeoutError:
            logger.warning("Working transport timed out")

    async def _refresh(self, message_id, sent):
        failures = 0
        while self.turns:
            self.changed.clear()
            body = self.body()
            if body != sent:
                try:
                    async with asyncio.timeout(10):
                        result = await self.adapter.edit_message(self.chat, message_id, body)
                except TimeoutError:
                    result = None
                if result and result.success:
                    sent, failures = body, 0
                else:
                    failures += 1
                    if result and not result.retryable:
                        failures = 3
                    if failures >= 3:
                        await self.changed.wait()
                        failures = 0
                    else:
                        await asyncio.sleep((result and result.retry_after) or 2 ** failures)
                    continue
                await asyncio.sleep(0.5)
                continue
            try:
                await asyncio.wait_for(self.changed.wait(), 60)
            except TimeoutError:
                continue
