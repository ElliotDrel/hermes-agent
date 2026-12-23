"""A Discord reconnect runs what the drop interrupted: input already saved and text still batching.

Real GatewayRunner, reconnect path, DiscordAdapter, SessionAuthority and SQLite; the agent turn and
the Discord connection are stand-ins. The missed-message scan is off, so nothing else can help.
"""
import asyncio
import time
from unittest.mock import AsyncMock

import pytest

from gateway.config import Platform
from tests.gateway.test_discord_missed_message_backfill import make_message
from tests.gateway.test_discord_receipt_reactions import Board, _adapter, _event, _owner
from tests.waiting import async_wait_until


@pytest.mark.asyncio
@pytest.mark.parametrize('state', ['saved', 'batching'])
async def test_reconnect_runs_interrupted_input_once(monkeypatch, tmp_path, state):
    from gateway.session_ingress_context import native_callback
    from gateway.session_results import execution_result

    settings = {'auto_thread': False, 'free_response_channels': ['123'], 'history_backfill': False}
    runner, old, authority = await _owner(monkeypatch, tmp_path, Board(), **settings)
    new, ran = _adapter(Board(), **settings), []
    new.gateway_runner = runner
    runner.config.platforms = {Platform.DISCORD: old.config}
    for adapter in (old, new):
        adapter._client.close = AsyncMock()
        adapter._ready_event.set()
        adapter._derive_connect_gates()
        adapter.connect, adapter.send = AsyncMock(return_value=True), old.send

    async def turn(event, source, quick_key, run_generation):
        ran.append(event.text)
        execution_result.get()['result'] = {'final_response': 'ok', 'messages': []}
        return 'ok'
    monkeypatch.setattr(runner, '_handle_message_with_agent', turn)
    monkeypatch.setattr(runner, '_create_adapter_off_loop_deps', AsyncMock(return_value=new))
    monkeypatch.setattr(runner, '_schedule_restart_notice_replay', lambda: None)

    if state == 'saved':
        event = _event(old, Board(), tmp_path, 1, 'hello')
        with monkeypatch.context() as held, native_callback(runner, event, runner._native_transport_homes[None]):
            held.setattr(authority, '_schedule', lambda ref: None)
            await authority.admit_native(event)
    else:
        message = make_message(message_id=1, content='hello')
        message.role_mentions = message.author.roles = []
        assert await old._dispatch_discord_message(message)
    flushes = list(old._pending_text_batch_tasks.values())
    old._set_fatal_error('discord_connection_lost', 'offline', retryable=True)
    await runner._handle_adapter_fatal_error_impl(old)
    await asyncio.gather(*flushes)
    await async_wait_until(lambda: not old._background_tasks, timeout=10, what='the old adapter went quiet')
    assert ran == [], 'offline: nothing may run yet'

    await runner._reconnect_failed_platform(Platform.DISCORD, time.monotonic() + 3600)
    assert runner.adapters[Platform.DISCORD] is new
    try:
        await async_wait_until(lambda: ran, timeout=10, what='the interrupted input ran')
        await async_wait_until(lambda: not new._background_tasks, timeout=10, what='turn closed')
        assert ran == ['hello'] and new._dedup.contains('1') is (state == 'batching')
    finally:
        await asyncio.to_thread(authority.db.close)
