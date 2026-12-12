"""Busy same-sender bursts become one shared-runtime admission.

Main merged a busy photo burst into the pending slot and debounced queue-mode text from one sender
(``BasePlatformAdapter._queue_text_debounce``) so a thought split over two messages ran as one
turn. The authority FIFO admits each input as it arrives, so the burst is held here for main's
bounded window first, then committed once through ``dispatch_shared_busy``. Every absorbed caller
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

from gateway.platforms.event import MessageEvent, MessageType
from gateway.platforms.helpers import sender_may_see_activity
from hermes_cli.observability.shared_metrics_busy import note_busy_merged, settle_busy_arrival, stamp_busy_arrival

logger = logging.getLogger(__name__)


@dataclass(eq=False)
class _Burst:
    head: MessageEvent
    done: asyncio.Future
    first_ts: float
    last_ts: float
    timer: asyncio.Task | None = None
    commit: asyncio.Task | None = None
    absorbed: list = field(default_factory=list)
    preparing: list[asyncio.Future] = field(default_factory=list)
    idle_delay: float | None = None
    stop_epoch: int = 0


def pending_input_ids(adapter) -> set[str]:
    """Backfill must never replay an input still owned by the profile's FIFO."""
    from gateway.session_authorities import active_authority, owner_scope
    from gateway.session_persistence import authority_persistence
    authority = active_authority(adapter.gateway_runner)
    if authority is None:
        return set()
    with owner_scope(authority):
        admissions = authority_persistence(authority).admissions
        pending = frozenset({"queued", "started", "unknown"})
        ids = set()
        for sid in admissions.pending_targets(statuses=pending):
            for row in admissions.list(session_id=sid):
                data = row.payload.get("native_text_v1", {}).get("event", {})
                if data.get("message_id"):
                    ids.update(data.get("member_ids") or [data["message_id"]])
        return ids


def reserve(adapter, event, member, present, idle_delay):
    """Claim arrival order before preparation. Only the existing commit chain may dispatch."""
    from gateway.platforms.base import coerce_plaintext_gateway_command
    if event.allow_gateway_control:
        coerce_plaintext_gateway_command(event)
    if (not adapter._message_handler or not adapter.gateway_runner or event.get_command()
            or adapter._drop_unresolved(event) or not sender_may_see_activity(adapter, event)):
        return None
    key = adapter._event_session_key(event)
    adapter._heal_stale_session_lock(key)
    bursts = _state(adapter, "_shared_bursts")
    burst = bursts.get(key)
    runner = adapter.gateway_runner
    busy = key in adapter._active_sessions or holds_busy_burst(adapter, key) or runner._is_session_running(key)
    now = time.monotonic()
    if burst and not _can_join(adapter, burst, event, now, idle_delay):
        _flush(adapter, key, burst)
        burst = None
    if burst is None:
        event.presentation = present(key, event, member, "busy" if busy else "idle")
        burst = bursts[key] = _Burst(event, asyncio.get_running_loop().create_future(), now, now,
                                    idle_delay=None if busy else idle_delay, stop_epoch=runner._route_stop_epoch(key))
        burst.done.add_done_callback(_report_refusal)
    else:
        burst.head.absorb_reply_context(event)
        event.presentation = burst.head.presentation
        event.presentation.receive(member)
        if burst.idle_delay is not None:
            burst.idle_delay = idle_delay
    if burst.idle_delay is None:
        stamp_busy_arrival(adapter, event)
    ready = asyncio.get_running_loop().create_future()
    burst.preparing.append(ready)
    burst.last_ts = now
    _arm(adapter, key, burst)
    if burst.idle_delay == 0 or (busy and adapter._busy_text_mode != "queue"):
        _flush(adapter, key, burst)
    return ready


def _can_join(adapter, burst, event, now, idle_delay):
    if not burst.preparing or not adapter._can_merge_text_debounce_events(burst.head, event):
        return False
    if burst.idle_delay is not None:
        return idle_delay > 0 and now < burst.last_ts + burst.idle_delay
    return now < min(burst.last_ts + adapter._busy_text_debounce_seconds,
                     burst.first_ts + adapter._busy_text_hard_cap_seconds)


def _report_refusal(done):
    if not done.cancelled() and (error := done.exception()):
        logger.error("Reserved burst was refused", exc_info=error)


async def _prepare_reserved(adapter, key, burst):
    from gateway.platforms.base import merge_pending_message_event
    from gateway.session_ingress import dispatch_shared_busy

    display = burst.head.presentation
    prepared = [event for event in await asyncio.gather(*burst.preparing) if event is not None]
    if not prepared:
        return  # each failed preparation withdrew its own member
    if burst.stop_epoch != adapter.gateway_runner._route_stop_epoch(key):
        display.cancel(burst.head)
        return
    head, *rest = prepared
    for event in rest:
        merge_pending_message_event({key: head}, key, event, merge_text=True)
        if burst.idle_delay is None:
            note_busy_merged(head, event)
    if not adapter._shared_runtime_owns_input(head):
        # A standalone runner has no admission rows. Its owning task is the delivery barrier.
        if adapter._busy_text_mode == "queue" and (owner := adapter._session_tasks.get(key)):
            await asyncio.wait({owner})
        if burst.stop_epoch != adapter.gateway_runner._route_stop_epoch(key):
            display.cancel(head)
            return
        await adapter.handle_message(head)
    elif burst.idle_delay is not None and key not in adapter._active_sessions:
        # A following reservation must also wait for the first turn's media capture and commit.
        from gateway.session_ingress import busy_commit
        committed = asyncio.get_running_loop().create_future()
        token = busy_commit.set(committed)
        try:
            head._gateway_accepted = adapter._start_session_processing(head, key)
        finally:
            busy_commit.reset(token)
        if head._gateway_accepted:
            await asyncio.wait({committed, adapter._session_tasks[key]}, return_when=asyncio.FIRST_COMPLETED)
    else:
        await dispatch_shared_busy(adapter, head, key, durable=True)
    if not head._gateway_accepted:
        display.drop()


def _kind(adapter, event):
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


async def dispatch_busy_burst(adapter, event, session_key):
    """``dispatch_shared_busy`` for one busy input, merging a same-sender PHOTO+PHOTO or
    queue-mode TEXT+TEXT burst first."""
    from gateway.platforms.base import merge_pending_message_event
    from gateway.session_ingress import dispatch_shared_busy
    stamp_busy_arrival(adapter, event)
    kind, bursts = _kind(adapter, event), _state(adapter, '_shared_bursts')
    while (burst := bursts.get(session_key)) is not None:
        if not burst.preparing and kind is not None and kind == _kind(adapter, burst.head) and adapter._can_merge_text_debounce_events(
                burst.head, event):
            merge_pending_message_event({session_key: burst.head}, session_key, event, merge_text=kind == 'text')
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

    if burst.idle_delay is not None:
        delay = burst.idle_delay

    async def fire():
        await asyncio.sleep(delay)
        await asyncio.shield(_flush(adapter, session_key, burst))
    burst.timer = _track(adapter, asyncio.create_task(fire()))


def _flush(adapter, session_key, burst):
    """Start committing ``burst`` (once), after any earlier commit for the route."""
    if burst.commit is None:
        if burst.preparing:
            burst.head.presentation.seal()
        bursts, tails = _state(adapter, '_shared_bursts'), _state(adapter, '_shared_burst_commits')
        if bursts.get(session_key) is burst:
            del bursts[session_key]
        if burst.timer is not asyncio.current_task():
            burst.timer.cancel()
        burst.commit = tails[session_key] = _track(adapter, asyncio.create_task(
            _commit(adapter, session_key, burst, tails.get(session_key))))
        burst.commit.add_done_callback(lambda task: tails.get(session_key) is task and tails.pop(session_key))
        burst.commit.add_done_callback(partial(_settle, burst))
    return burst.commit


async def _commit(adapter, session_key, burst, previous):
    from gateway.session_ingress import dispatch_shared_busy
    if previous is not None:
        await asyncio.wait({previous})
    try:
        if burst.preparing:
            return await _prepare_reserved(adapter, session_key, burst)
        # Durable: this task is what the chat's next burst, a command barrier and /restart wait on, so
        # it ends once the row is committed, not when its FIFO position is fixed behind a capture.
        await dispatch_shared_busy(adapter, burst.head, session_key, durable=True)
    except Exception:
        if not _serial(adapter):
            raise  # every absorbed caller sees it (``_settle``)
        # No caller waits on a serial reader's burst: log it as its receive loop would have.
        logger.exception('[%s] Busy burst for %s was not queued', adapter.name, session_key)


def _settle(burst, task):
    """Every absorbed caller sees the merged admission's outcome, refusal or cancellation."""
    if burst.done.done():
        return
    if burst.preparing and (task.cancelled() or task.exception()):
        burst.head.presentation.drop()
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
    burst = adapter.__dict__.get('_shared_bursts', {}).pop(session_key, None)
    if burst is not None:
        burst.timer.cancel()
        if burst.preparing:
            burst.head.presentation.cancel(burst.head)
        settle_busy_arrival(burst.head, discarded=True)
        burst.done.done() or burst.done.set_result(None)
