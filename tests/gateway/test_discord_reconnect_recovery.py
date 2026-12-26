"""A primary Discord reconnect runs a saved message that had not started.

The real gateway and Discord adapters use SQLite with a simulated connection and agent turn.
The missed-message scan is disabled so only the durable queue can supply the input.
"""
import asyncio
import time
from unittest.mock import AsyncMock

import pytest

from gateway.config import Platform
from hermes_state_runtime import get_session_admission
from tests.gateway.test_discord_receipt_reactions import Board, _adapter, _event, _owner
from tests.waiting import async_wait_until


@pytest.mark.asyncio
async def test_discord_reconnect_runs_saved_input_once(monkeypatch, tmp_path):
    from gateway.session_ingress_context import native_callback
    from gateway.session_results import execution_result

    settings = {'missed_message_backfill': {'enabled': False}}
    runner, old, authority = await _owner(monkeypatch, tmp_path, Board(), **settings)
    new, ran = _adapter(Board(), **settings), []
    new.gateway_runner = runner
    runner.config.platforms = {Platform.DISCORD: old.config}
    for adapter in (old, new):
        adapter._client.close = AsyncMock()
        adapter._client.guilds = []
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

    try:
        event = _event(old, Board(), tmp_path, 1, 'hello')
        # Disconnect after the SQLite commit but before the queue starts draining.
        with monkeypatch.context() as held, native_callback(runner, event, runner._native_transport_homes[None]):
            held.setattr(authority, '_schedule', lambda ref: None)
            receipt = await authority.admit_native(event)
        assert receipt.status == 'queued'
        old._set_fatal_error('discord_connection_lost', 'offline', retryable=True)
        await runner._handle_adapter_fatal_error_impl(old)
        assert ran == []

        await runner._reconnect_failed_platform(Platform.DISCORD, time.monotonic() + 3600)
        assert runner.adapters[Platform.DISCORD] is new
        await async_wait_until(lambda: ran, timeout=10, what='the saved message to run')
        await asyncio.wait_for(authority.sessions[receipt.ref.session_id].task, timeout=10)
        assert ran == ['hello']
        assert get_session_admission(authority.db, admission_id=receipt.admission_id)['status'] == 'terminal'
    finally:
        await asyncio.to_thread(authority.db.close)
