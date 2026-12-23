"""A busy batch held for its window starts as soon as the conversation goes idle (HERMES-FORK-036).

Queue-mode input sent during a turn is held for its sliding window. When the running turn ends and
nothing else holds the route, the window has nothing left to wait for: the batch commits at once. While
the route is still busy (a guard, a running turn, an earlier queued turn) the window slides as before,
so FIFO order and one-turn-at-a-time hold. ``/new`` after that start cancels the turn the batch became
instead of finding held text to drop (#81370); it never runs in the new conversation.
Real GatewayRunner, DiscordAdapter, SessionAuthority and drain over SQLite; the turn is a stand-in.
"""
import asyncio
import time

import pytest

from tests.waiting import async_wait_until

_WINDOW = 30.0  # far longer than any step: a batch that starts early was released by the idle route


async def _rig(monkeypatch, blocking):
    """``blocking``: texts whose turn parks until ``gates[text]`` is set."""
    from gateway.config import GatewayConfig, Platform, PlatformConfig
    from gateway.platforms.base import SendResult
    from gateway.run import GatewayRunner
    from gateway.session_authority import initialize_session_authority
    from gateway.session_results import execution_result
    from plugins.platforms.discord.adapter import DiscordAdapter

    monkeypatch.setenv('DISCORD_ALLOWED_USERS', '42')
    runner = GatewayRunner(GatewayConfig())
    adapter = DiscordAdapter(PlatformConfig(enabled=True, token='fixture-token', typing_indicator=False))
    log, sessions = [], {}

    async def send(chat_id, content, reply_to=None, metadata=None):
        log.append(f'send {content}')
        return SendResult(success=True, message_id='sent')
    monkeypatch.setattr(adapter, 'send', send)
    adapter.gateway_runner = runner
    runner.adapters = {Platform.DISCORD: adapter}
    authority = await initialize_session_authority(runner, profile_id='default', instance_id='owner')
    runner._wire_adapter_handlers(adapter, busy_text_mode='queue', busy_text_timing=(_WINDOW, _WINDOW))
    gates = {text: asyncio.Event() for text in blocking}

    async def turn(event, source, quick_key, run_generation):
        log.append(f'turn {event.text}')
        sessions.setdefault(event.text, runner.session_store.peek_session_id(quick_key))
        if event.text in gates:
            await gates[event.text].wait()
        log.append(f'end {event.text}')
        execution_result.get()['result'] = {'final_response': f'reply {event.text}', 'messages': []}
        return f'reply {event.text}'
    monkeypatch.setattr(runner, '_handle_message_with_agent', turn)
    return adapter, authority, gates, log, sessions


async def _held(adapter, source, text, mid):
    from gateway.platforms.event import MessageEvent
    from gateway.session_ingress_burst import holds_busy_burst
    key = adapter._event_session_key(MessageEvent(text='', source=source))
    caller = asyncio.create_task(adapter.handle_message(MessageEvent(text=text, source=source, message_id=mid)))
    await async_wait_until(lambda: holds_busy_burst(adapter, key), timeout=5, what=f'{text} held as a burst')
    return caller


async def _settle(authority):
    await async_wait_until(lambda: all(live.task is None or live.task.done() for live in authority.sessions.values()),
                           timeout=10, what='the drains to exit')
    await asyncio.to_thread(authority.db.close)


@pytest.mark.asyncio
async def test_held_text_starts_when_the_turn_ends_after_its_delivery(monkeypatch):
    from gateway.platforms.event import MessageEvent

    adapter, authority, gates, log, _ = await _rig(monkeypatch, {'A'})
    source = adapter.build_source(chat_id='dm-42', chat_type='dm', user_id='42')
    await adapter.handle_message(MessageEvent(text='A', source=source, message_id='A'))
    await async_wait_until(lambda: 'turn A' in log, timeout=10, what='A running')
    held = await _held(adapter, source, 'B', 'B')
    started = time.monotonic()
    gates['A'].set()
    await async_wait_until(lambda: 'turn B' in log, timeout=10, what='B started by the idle route')
    assert time.monotonic() - started < _WINDOW, 'B waited out its window'
    assert log[:4] == ['turn A', 'end A', 'send reply A', 'turn B'], 'A delivered before B started'
    await asyncio.wait_for(held, 10)
    await async_wait_until(lambda: 'send reply B' in log, timeout=10, what='B delivered')
    await _settle(authority)


@pytest.mark.asyncio
async def test_held_text_waits_behind_a_queued_turn_and_never_overlaps_it(monkeypatch):
    """B2's window keeps sliding while B1, already queued ahead of it, runs; it starts when B1 ends."""
    from gateway.platforms.event import MessageEvent
    import gateway.session_ingress_burst as bursts

    adapter, authority, gates, log, _ = await _rig(monkeypatch, {'A', 'B1'})
    source = adapter.build_source(chat_id='dm-42', chat_type='dm', user_id='42')
    key = adapter._event_session_key(MessageEvent(text='', source=source))
    await adapter.handle_message(MessageEvent(text='A', source=source, message_id='A'))
    await async_wait_until(lambda: 'turn A' in log, timeout=10, what='A running')
    first = await _held(adapter, source, 'B1', 'B1')
    queued = adapter._shared_bursts[key]
    bursts._flush(adapter, key, queued)  # B1's window closed: it queues behind A
    await asyncio.wait_for(asyncio.wait({queued.commit}), 10)
    second = await _held(adapter, source, 'B2', 'B2')
    gates['A'].set()
    await async_wait_until(lambda: 'turn B1' in log, timeout=10, what='B1 running')
    assert key in adapter._shared_bursts and 'turn B2' not in log, 'B2 jumped the queue'
    started = time.monotonic()
    gates['B1'].set()
    await async_wait_until(lambda: 'turn B2' in log, timeout=10, what='B2 started when B1 ended')
    assert time.monotonic() - started < _WINDOW
    assert log.index('send reply B1') < log.index('turn B2'), 'B2 started before B1 ran and delivered'
    await asyncio.wait_for(asyncio.gather(first, second), 10)
    await async_wait_until(lambda: 'send reply B2' in log, timeout=10, what='B2 delivered')
    await _settle(authority)


@pytest.mark.asyncio
async def test_queue_command_runs_after_the_message_held_before_it(monkeypatch):
    """A turn of its own does not mean ahead of its turn: B was sent first, so B runs first."""
    from gateway.platforms.event import MessageEvent

    adapter, authority, gates, log, _ = await _rig(monkeypatch, {'A'})
    source = adapter.build_source(chat_id='dm-42', chat_type='dm', user_id='42')
    await adapter.handle_message(MessageEvent(text='A', source=source, message_id='A'))
    await async_wait_until(lambda: 'turn A' in log, timeout=10, what='A running')
    held = await _held(adapter, source, 'B', 'B')
    await asyncio.wait_for(adapter.handle_message(MessageEvent(text='/queue C', source=source, message_id='C')), 10)
    gates['A'].set()
    await async_wait_until(lambda: 'send reply B' in log and 'send reply C' in log, timeout=20, what='both follow-ups')
    await asyncio.wait_for(held, 10)
    assert [line for line in log if line.startswith('turn')] == ['turn A', 'turn B', 'turn C']
    await _settle(authority)


@pytest.mark.asyncio
async def test_held_text_rewritten_into_a_command_does_not_wait_for_its_own_batch(monkeypatch):
    from gateway.platforms.event import MessageEvent
    import gateway.session_ingress_burst as bursts

    async def hooks(name, **kwargs):
        rewrite = name == 'pre_gateway_dispatch' and kwargs['event'].text == 'B'
        return [{'action': 'rewrite', 'text': '/queue C'}] if rewrite else []
    adapter, authority, gates, log, _ = await _rig(monkeypatch, {'A'})
    monkeypatch.setattr('hermes_cli.lifecycle.ainvoke_hook', hooks)
    source = adapter.build_source(chat_id='dm-42', chat_type='dm', user_id='42')
    await adapter.handle_message(MessageEvent(text='A', source=source, message_id='A'))
    await async_wait_until(lambda: 'turn A' in log, timeout=10, what='A running')
    held = await _held(adapter, source, 'B', 'B')
    key = adapter._event_session_key(MessageEvent(text='', source=source))
    bursts._flush(adapter, key, adapter._shared_bursts[key])
    await asyncio.wait_for(held, 10)
    gates['A'].set()
    await async_wait_until(lambda: 'send reply C' in log, timeout=10, what='the rewritten turn')
    await _settle(authority)


@pytest.mark.asyncio
@pytest.mark.parametrize('queued_turn', [False, True])
async def test_stop_discards_the_batch_so_the_stopped_turn_ending_releases_nothing(monkeypatch, queued_turn):
    """/stop while busy drops the held batch (as before), whether the running turn holds the adapter
    guard or is a queued one; the turn ending afterwards finds nothing to release."""
    from gateway.platforms.event import MessageEvent
    from gateway.session_ingress_burst import holds_busy_burst
    import gateway.session_ingress_burst as bursts

    adapter, authority, gates, log, _ = await _rig(monkeypatch, {'A', 'B1'})
    source = adapter.build_source(chat_id='dm-42', chat_type='dm', user_id='42')
    key = adapter._event_session_key(MessageEvent(text='', source=source))
    await adapter.handle_message(MessageEvent(text='A', source=source, message_id='A'))
    await async_wait_until(lambda: 'turn A' in log, timeout=10, what='A running')
    running = 'A'
    if queued_turn:
        await _held(adapter, source, 'B1', 'B1')
        queued = adapter._shared_bursts[key]
        bursts._flush(adapter, key, queued)  # B1 queues behind A
        await asyncio.wait_for(asyncio.wait({queued.commit}), 10)
    held = await _held(adapter, source, 'B2', 'B2')
    if queued_turn:
        gates['A'].set()
        await async_wait_until(lambda: 'turn B1' in log, timeout=10, what='B1 running')
        await async_wait_until(lambda: key not in adapter._active_sessions, timeout=10, what='A released its guard')
        running = 'B1'
    await adapter.handle_message(MessageEvent(text='/stop', source=source, message_id='S'))
    await asyncio.wait_for(held, 10)
    assert not holds_busy_burst(adapter, key), 'the stop did not discard the held batch'
    gates[running].set()
    await async_wait_until(lambda: f'end {running}' in log, timeout=10, what='the stopped turn to end')
    await async_wait_until(lambda: key not in adapter._active_sessions, timeout=10, what='the route to go idle')
    assert not holds_busy_burst(adapter, key) and 'turn B2' not in log
    await _settle(authority)


@pytest.mark.asyncio
@pytest.mark.parametrize('command,cancelled,refused', [('new', True, False), ('status', False, False),
                                                       ('new', False, True)])
async def test_idle_command_right_after_the_batch_started(monkeypatch, command, cancelled, refused):
    """The batch is a turn the moment the agent goes idle, so an immediate /new cancels that turn: it
    never runs in, or leaks its text into, the new conversation. A refused /new or /status leaves it."""
    from gateway.config import Platform, PlatformConfig
    from gateway.platforms.event import MessageEvent

    adapter, authority, gates, log, sessions = await _rig(monkeypatch, {'A', 'B'})
    source = adapter.build_source(chat_id='dm-42', chat_type='dm', user_id='42')
    runner = adapter.gateway_runner
    monkeypatch.setattr(runner, '_read_user_config', lambda: {'approvals': {'destructive_slash_confirm': False}})
    if refused:
        runner.config.platforms[Platform.DISCORD] = PlatformConfig(
            enabled=True, extra={'allow_admin_from': ['99'], 'user_allowed_commands': ['status']})
        assert runner._check_slash_access(source, command) is not None
    key = adapter._event_session_key(MessageEvent(text='', source=source))
    await adapter.handle_message(MessageEvent(text='A', source=source, message_id='A'))
    await async_wait_until(lambda: 'turn A' in log, timeout=10, what='A running')
    held = await _held(adapter, source, 'B', 'B')
    old = runner.session_store.peek_session_id(key)
    gates['A'].set()
    await async_wait_until(lambda: 'turn B' in log, timeout=10, what='the batch running')
    command_task = asyncio.create_task(
        adapter.handle_message(MessageEvent(text=f'/{command}', source=source, message_id='C')))
    if cancelled:
        await asyncio.wait_for(asyncio.shield(command_task), 10)  # /new arrived while B is still running
    gates['B'].set()
    await asyncio.wait_for(asyncio.gather(held, command_task), 10)
    if cancelled:
        await async_wait_until(lambda: runner.session_store.peek_session_id(key) != old, timeout=10, what='the reset')
        assert sessions['B'] == old, 'B ran in the new conversation'
        await adapter.handle_message(MessageEvent(text='D', source=source, message_id='D'))
        await async_wait_until(lambda: 'D' in sessions, timeout=10, what='a message after /new')
        assert sessions['D'] != old and 'turn B' not in log[log.index('turn D'):]
    else:
        await async_wait_until(lambda: 'send reply B' in log, timeout=10, what='B ran')
    await _settle(authority)


@pytest.mark.asyncio
async def test_a_paused_queue_does_not_release_the_batch(monkeypatch):
    """A drain that stops because another worker holds the head row is not an idle route."""
    from gateway.session_contract import SessionRef
    from gateway.platforms.event import MessageEvent
    import gateway.session_ingress_burst as bursts

    adapter, authority, gates, log, _ = await _rig(monkeypatch, {'A'})
    source = adapter.build_source(chat_id='dm-42', chat_type='dm', user_id='42')
    key = adapter._event_session_key(MessageEvent(text='', source=source))
    await adapter.handle_message(MessageEvent(text='A', source=source, message_id='A'))
    await async_wait_until(lambda: 'turn A' in log, timeout=10, what='A running')
    first = await _held(adapter, source, 'B1', 'B1')
    queued = adapter._shared_bursts[key]
    bursts._flush(adapter, key, queued)  # B1 queues behind A
    await asyncio.wait_for(asyncio.wait({queued.commit}), 10)
    second = await _held(adapter, source, 'B2', 'B2')
    session_id, live = next((sid, live) for sid, live in authority.sessions.items() if live.route == key)
    claim = authority._claim_with_retry

    async def blocked(ref, live):
        return None, {'admission_id': 'other-worker'}
    monkeypatch.setattr(authority, '_claim_with_retry', blocked)
    gates['A'].set()
    await async_wait_until(lambda: live.task.done() and key not in adapter._active_sessions,
                           timeout=10, what='the drain to pause')
    await asyncio.sleep(0)
    assert key in adapter._shared_bursts, 'a paused queue released the held batch'
    monkeypatch.setattr(authority, '_claim_with_retry', claim)
    authority._schedule(SessionRef('default', session_id))  # the other worker finished
    await async_wait_until(lambda: 'send reply B2' in log, timeout=10, what='the queue, then the batch')
    assert log.index('send reply B1') < log.index('turn B2')
    await asyncio.wait_for(asyncio.gather(first, second), 10)
    await _settle(authority)
