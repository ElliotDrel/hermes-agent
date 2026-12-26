"""Busy same-sender bursts become one shared-runtime admission.

Main merged a busy photo burst into the pending slot and debounced queue-mode text from one sender
(``BasePlatformAdapter._queue_text_debounce``) so a thought split over two messages ran as one
turn. The authority FIFO admits each input as it arrives, so the burst is held here for main's
bounded window first (cut short once its route goes idle, ``release_idle_burst``), then committed once
through ``dispatch_shared_busy``. Every absorbed caller
returns only after that commit, with its acceptance copied from it (committed before ACK), and
input that arrives later never commits before the burst. An adapter declaring
``serial_receive_loop`` (Signal, IRC, ...) delivers a chat's next input only after this returns, and
returning triggers no acknowledgement, so its caller returns once the input is held, as main
returned once merged. Its reader still never runs ahead of what it returned on: a chat holds at
most one uncommitted burst (the next one waits for that commit, main's backpressure), and a
command first waits until every earlier input of that reader has committed (``burst_gate``).
"""
import asyncio
from dataclasses import dataclass, field
from functools import partial
import logging
import time
import weakref

from gateway.platforms.event import MessageEvent, MessageType
from gateway.config import Platform
from gateway.receipt_drops import notify_dropped, _call
from hermes_cli.observability.shared_metrics_busy import note_busy_merged, settle_busy_arrival, stamp_busy_arrival

logger = logging.getLogger(__name__)
_first_commits = weakref.WeakKeyDictionary()  # an idle chat's turn task -> its input's queue commit


@dataclass(eq=False)
class _Burst:
    head: MessageEvent
    done: asyncio.Future
    first_ts: float
    last_ts: float
    timer: asyncio.Task | None = None
    commit: asyncio.Task | None = None
    absorbed: list = field(default_factory=list)
    # Receipt order is retained while attachments prepare independently.
    receipts: dict = field(default_factory=dict)
    # Each reserved message as it was on receipt: sender and quote are known before its downloads.
    stubs: dict = field(default_factory=dict)
    prepared: asyncio.Event | None = None
    number: int | None = None
    idle: bool = False

    def fill(self, adapter, event):
        """Complete a reservation with downloaded media or already-batched text."""
        for mid in event.message_ids():
            adapter._shared_burst_receipts.pop(mid, None)
        if str(event.message_id) not in self.receipts:
            return False
        self.receipts[str(event.message_id)] = event
        if all(item is not None for item in self.receipts.values()):
            self.prepared.set()
        return True

    def reject_incomplete(self, adapter, session_key):
        """Refuse the whole reserved input, including members already handed to this batch."""
        ids = _burst_message_ids(self)
        self.receipts.clear()
        self.head._gateway_accepted = False
        self.prepared.set()
        _flush(adapter, session_key, self)
        notify_dropped(adapter, self.head.source, ids)
        return ids


def _kind(adapter, event):
    if event.source.platform == Platform.DISCORD:
        return "user" if not event.internal and not event.is_command() else None
    if event.message_type == MessageType.PHOTO and not event.internal:
        return 'photo'
    return 'text' if adapter._is_queue_text_debounce_candidate(event) else None


def _state(adapter, name):
    return adapter.__dict__.setdefault(name, {})


def _serial(adapter):
    return getattr(adapter, 'serial_receive_loop', False)


def holds_busy_burst(adapter, session_key):
    """A burst is held or committing: later input for the route must queue behind it."""
    return any(session_key in adapter.__dict__.get(name, ()) for name in ('_shared_bursts', '_shared_burst_commits'))


def _ran_dry(drain):
    """The drain ended with nothing queued. A paused one returns None: its rows still wait for another
    worker's turn or a person's decision."""
    return drain is None or (drain.done() and not drain.cancelled() and not drain.exception() and drain.result())


def release_idle_burst(adapter, session_key):
    """A turn ended: a held burst has nothing left to wait for, so its window closes now. Idle is no
    adapter guard and every FIFO drain of the route run dry (the drain runs every kind of turn, first,
    queued or automation, and delivers each reply before it moves on). Otherwise the window slides as
    before; ``_commit`` still waits for reserved downloads and earlier commits. A stopping gateway
    refuses new input, so releasing there would only turn the held batch into a refusal."""
    burst = adapter.__dict__.get('_shared_bursts', {}).get(session_key)
    runner = getattr(adapter, 'gateway_runner', None)
    if burst is None or session_key in adapter._active_sessions or getattr(runner, '_draining', False):
        return
    from gateway.session_authorities import all_authorities
    if all(_ran_dry(live.task) for authority in all_authorities(runner)
           for live in authority.sessions.values() if live.route == session_key):
        _flush(adapter, session_key, burst)


def release_drained_route(runner, live, _task):
    """A FIFO drain ended: the route's held burst may start now."""
    if (adapter := runner._delivery_adapter_for(live.source)) is not None:
        release_idle_burst(adapter, live.route)


def _fits(adapter, burst, event):
    """One turn keeps one sender and one quote. A reserved batch merges only when it commits, so its
    head shows neither a later member's quote nor that a member was dropped: ask every member it holds."""
    if burst.prepared is None:
        return adapter._can_merge_text_debounce_events(burst.head, event)
    return burst.head.same_burst_sender(event) and not any(
        (member or burst.stubs[mid]).reply_context_conflicts(event) for mid, member in burst.receipts.items())


def reserve_busy_receipt(adapter, event, session_key):
    """Reserve membership before downloads; the existing holder owns both timer and batch number."""
    bursts = _state(adapter, '_shared_bursts')
    burst = bursts.get(session_key)
    if burst is not None and (burst.prepared is None or not _fits(adapter, burst, event)):
        _flush(adapter, session_key, burst)
        burst = None
    now = time.monotonic()
    if burst is None:
        burst = bursts[session_key] = _Burst(event, asyncio.get_running_loop().create_future(), now, now,
                                           prepared=asyncio.Event())
    burst.receipts[str(event.message_id)], burst.stubs[str(event.message_id)] = None, event
    burst.prepared.clear()
    _state(adapter, '_shared_burst_receipts')[str(event.message_id)] = burst
    burst.last_ts = now
    _arm(adapter, session_key, burst)
    return burst


def drop_busy_receipts(adapter, message_ids):
    """Release preparation holds; keep cancelled reservations identifiable until dispatch/guard exit."""
    for mid in message_ids:
        burst = adapter.__dict__.get('_shared_burst_receipts', {}).get(mid)
        if burst is not None:
            burst.receipts.pop(mid, None)
            if not burst.receipts:
                burst.number = None
            if all(event is not None for event in burst.receipts.values()):
                burst.prepared.set()


def _burst_message_ids(burst):
    if burst.prepared is None:
        return burst.head.message_ids()
    return list(dict.fromkeys(mid for key, item in burst.receipts.items()
                              for mid in (item.message_ids() if item else [key])))


async def burst_gate(adapter, event, session_key):
    """``handle_message``'s entry check. True: a held or committing burst owns the route, so this
    shared-runtime input must queue behind it. A command on a serial reader first waits for every
    input that reader already returned on, as main's reader reached it only after their commits:
    every held burst commits now, and every pending commit lands before the command runs. That
    includes the chat's own burst under /stop, /new and /reset: the sender is not authorized yet,
    so an accepted command cancels the queued row (``_hm_stop_owner_turn``), a refused one keeps it."""
    if adapter._shared_runtime_owns_input(event):
        return holds_busy_burst(adapter, session_key)
    if event.get_command() and _serial(adapter):
        for key, burst in list(adapter.__dict__.get('_shared_bursts', {}).items()):
            _flush(adapter, key, burst)
        if pending := list(adapter.__dict__.get('_shared_burst_commits', {}).values()):
            await asyncio.wait(pending)
        if held := list(adapter.__dict__.get('_uncommitted_inputs', ())):
            await asyncio.wait(held)  # a non-burst input released behind an earlier one, not durable yet
    return False


def start_first_input(adapter, event, session_key):
    """Start an idle chat's turn, noting when its input is queued: a burst sent after it commits behind it."""
    from gateway.session_ingress import busy_commit
    if event.internal or _serial(adapter) or not adapter._shared_runtime_owns_input(event):
        return adapter._start_session_processing(event, session_key)
    committed = asyncio.get_running_loop().create_future()
    token = busy_commit.set(committed)
    try:
        started = adapter._start_session_processing(event, session_key)
    finally:
        busy_commit.reset(token)
    if (turn := adapter._session_tasks.get(session_key)) is not None:
        _first_commits[turn] = committed
    return started


async def dispatch_busy_burst(adapter, event, session_key):
    """Merge same-sender busy input before admission (all user content on Discord)."""
    from gateway.platforms.base import merge_pending_message_event
    from gateway.session_ingress import dispatch_shared_busy
    stamp_busy_arrival(adapter, event)
    reservations = adapter.__dict__.get('_shared_burst_receipts', {})
    reserved = reservations.get(str(event.message_id))
    if reserved is not None:
        if not reserved.fill(adapter, event):
            event._gateway_accepted = False
            return
        return await _accepted(adapter, reserved, event)
    kind, bursts = _kind(adapter, event), _state(adapter, '_shared_bursts')
    while (burst := bursts.get(session_key)) is not None:
        if kind is not None and kind == _kind(adapter, burst.head) and _fits(adapter, burst, event):
            if burst.prepared is not None:
                burst.receipts[str(event.message_id)] = event
                if all(item is not None for item in burst.receipts.values()):
                    burst.prepared.set()
            else:
                merge_pending_message_event({session_key: burst.head}, session_key, event, merge_text=kind in ('text', 'user'))
                burst.absorbed.append(event)
                note_busy_merged(burst.head, event)
            burst.last_ts = time.monotonic()
            _arm(adapter, session_key, burst)
            return await _accepted(adapter, burst, event)
        # A different sender, kind or quote: the held burst commits first. Its commit is now the route's
        # tail, and this input takes its place behind it NOW, before anything is awaited, so a later
        # arrival cannot start a burst that commits ahead of this one.
        _flush(adapter, session_key, burst)
    previous = _state(adapter, '_shared_burst_commits').get(session_key)
    if kind is not None and previous is not None and not previous.done() and _serial(adapter):
        await asyncio.wait({previous})  # one uncommitted burst per chat: the reader waits, as on main
        return await dispatch_busy_burst(adapter, event, session_key)  # a burst may have started meanwhile
    if kind is None:
        if previous is not None:
            await asyncio.wait({previous})
        return await dispatch_shared_busy(adapter, event, session_key)
    now = time.monotonic()
    burst = bursts[session_key] = _Burst(event, asyncio.get_running_loop().create_future(), now, now)
    _arm(adapter, session_key, burst)
    return await _accepted(adapter, burst, event)


async def _accepted(adapter, burst, event):
    if _serial(adapter):
        return  # waiting out the hold window here would keep the burst's next input unread
    await asyncio.shield(burst.done)  # raises the merged admission's own refusal
    event._gateway_accepted = burst.head._gateway_accepted


def _track(adapter, task):
    adapter._background_tasks.add(task)
    task.add_done_callback(adapter._background_tasks.discard)
    return task


def _arm(adapter, session_key, burst):
    if burst.timer is not None:
        burst.timer.cancel()
    delay = max(0.0, min(burst.last_ts + adapter._busy_text_debounce_seconds,
                         burst.first_ts + adapter._busy_text_hard_cap_seconds) - time.monotonic())

    async def fire():
        if burst.idle:
            # No debounce for idle input. Only collect messages that overlap preparation.
            try:
                async with asyncio.timeout(burst.first_ts + adapter._busy_text_hard_cap_seconds - time.monotonic()):
                    await burst.prepared.wait()
            except TimeoutError:
                pass  # close membership; the commit still waits for the reserved downloads
        else:
            await asyncio.sleep(delay)
        await asyncio.shield(_flush(adapter, session_key, burst))
    burst.timer = _track(adapter, asyncio.create_task(fire()))


def _flush(adapter, session_key, burst):
    """Start committing ``burst`` (once), after any earlier commit for the route."""
    if burst.commit is None:
        bursts, tails = _state(adapter, '_shared_bursts'), _state(adapter, '_shared_burst_commits')
        if bursts.get(session_key) is burst:
            del bursts[session_key]
        if burst.timer is not asyncio.current_task():
            burst.timer.cancel()
        _call(adapter, 'on_busy_burst_closed', burst.head.source, _burst_message_ids(burst))
        burst.commit = tails[session_key] = _track(adapter, asyncio.create_task(
            _commit(adapter, session_key, burst, tails.get(session_key))))
        burst.commit.add_done_callback(lambda task: tails.get(session_key) is task and tails.pop(session_key))
        burst.commit.add_done_callback(partial(_settle, burst))
    return burst.commit


async def _commit(adapter, session_key, burst, previous):
    from gateway.session_ingress import dispatch_shared_busy
    try:
        # Empty batches still own their predecessor's FIFO position.
        if previous is not None:
            await asyncio.wait({previous})
        turn = adapter._session_tasks.get(session_key)
        if turn in _first_commits:
            await asyncio.wait({_first_commits[turn], turn}, return_when=asyncio.FIRST_COMPLETED)
        if burst.prepared is not None:
            await burst.prepared.wait()
            events = list(burst.receipts.values())
            if not events:
                release_idle_burst(adapter, session_key)  # no turn follows to release the batch behind this one
                return
            from gateway.platforms.base import merge_pending_message_event
            burst.head = events[0]
            for event in events[1:]:
                merge_pending_message_event({session_key: burst.head}, session_key, event, merge_text=True)
                note_busy_merged(burst.head, event)
        # Durable: this task is what the chat's next burst, a command barrier and /restart wait on, so
        # it ends once the row is committed, not when its FIFO position is fixed behind a capture.
        await dispatch_shared_busy(adapter, burst.head, session_key, durable=True)
    except (Exception, asyncio.CancelledError) as exc:
        notify_dropped(adapter, burst.head.source, _burst_message_ids(burst))  # never queued: clear its waiting marks
        if isinstance(exc, asyncio.CancelledError) or not _serial(adapter):
            raise  # every absorbed caller sees it (``_settle``)
        # No caller waits on a serial reader's burst: log it as its receive loop would have.
        logger.exception('[%s] Busy burst for %s was not queued', adapter.name, session_key)


def _settle(burst, task):
    """Every absorbed caller sees the merged admission's outcome, refusal or cancellation."""
    if burst.done.done():
        return
    if task.cancelled():
        burst.done.cancel()
    elif task.exception() is not None:
        burst.done.set_exception(task.exception())
    else:
        burst.done.set_result(None)


def _undurable(adapter):
    """Inputs the reader already returned on that are not committed yet: held bursts, burst commits
    and busy inputs released before their commit (``session_ingress._hold_until_committed``)."""
    pending = [burst.done for burst in adapter.__dict__.get('_shared_bursts', {}).values()]
    pending += [*adapter.__dict__.get('_shared_burst_commits', {}).values(),
                *adapter.__dict__.get('_uncommitted_inputs', ())]
    return [future for future in pending if not future.done()]


async def when_returned_inputs_durable(adapter, persist):
    """Run ``persist()`` once every input a serial reader returned on is committed: a reader that
    saves its own receive cursor after the call returns (Buzz) must not advance it past a held burst,
    or a restart in the hold window loses it. Inline when nothing is pending; otherwise one tracked
    task per adapter, so the reader reads on (a lost cursor write only replays inputs admission
    already holds). ``persist`` carries the cursor as of this call; while that task waits, a newer
    call replaces it, and the task picks the newest in the same step that saw nothing pending, so
    an input that arrives during the write's I/O is never in it."""
    if getattr(adapter, '_durable_persist', None) is not None:
        adapter._durable_persist = persist
        return
    if not _undurable(adapter):
        await persist()
        return
    adapter._durable_persist = persist

    async def later():
        try:
            while pending := _undurable(adapter):
                await asyncio.wait(pending)
        finally:
            latest = adapter.__dict__.pop('_durable_persist', None)
        await latest()
    _track(adapter, asyncio.create_task(later()))


def discard_busy_burst(adapter, session_key):
    """``/stop`` / ``/new`` drop a held burst as main dropped its debounce buffer; nothing was ACKed."""
    held = adapter.__dict__.get('_shared_bursts', {}).pop(session_key, None)
    preparing = [burst for burst in adapter.__dict__.get('_shared_burst_receipts', {}).values()
                 if adapter._source_session_key(burst.head.source) == session_key]
    for burst in dict.fromkeys([held, *preparing]):
        if burst is None:
            continue
        burst.timer.cancel()
        if burst.commit is not None:
            burst.commit.cancel()
        notify_dropped(adapter, burst.head.source, _burst_message_ids(burst))
        burst.head._gateway_accepted = False
        settle_busy_arrival(burst.head, discarded=True)
        burst.done.done() or burst.done.set_result(None)
