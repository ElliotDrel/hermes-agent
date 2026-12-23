"""Discord messages start turns in the order they were sent, whatever their downloads take.

Real GatewayRunner, DiscordAdapter, SessionAuthority and SQLite; the agent turn, Discord's message
objects and the attachment download are stand-ins.
"""
import asyncio
from contextlib import suppress
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from tests.gateway.test_discord_missed_message_backfill import FakeChannel, make_message
from tests.gateway.test_discord_receipt_reactions import Board, _owner
from tests.waiting import async_wait_until


@pytest.mark.asyncio
@pytest.mark.parametrize('window', [15, 0])
@pytest.mark.parametrize('sent, slow_downloads', [
    (['photo', 'caption'], [1]),
    (['photo', 'photo', 'photo'], [2, 1]),  # the last one is ready at once
    (['caption', 'photo'], []),
])
async def test_turns_start_in_send_order(monkeypatch, tmp_path, sent, slow_downloads, window):
    from gateway.session_results import execution_result

    runner, adapter, authority = await _owner(monkeypatch, tmp_path, Board(), auto_thread=False,
                                              free_response_channels=['123'], history_backfill=False)
    adapter._busy_text_debounce_seconds = window
    adapter._ready_event.set()
    adapter._derive_connect_gates()
    ran, started, ready = [], asyncio.Event(), {mid: asyncio.Event() for mid in slow_downloads}

    async def turn(event, source, quick_key, run_generation):
        ran.extend(event.message_ids())
        started.set()
        execution_result.get()['result'] = {'final_response': 'ok', 'messages': []}
        return 'ok'

    async def download(attachments):
        for attachment in attachments:
            if attachment.id in ready:
                await ready[attachment.id].wait()
        return ['p.png'] * len(attachments), ['image/png'] * len(attachments), [False] * len(attachments), None
    monkeypatch.setattr(runner, '_handle_message_with_agent', turn)
    monkeypatch.setattr(adapter, '_collect_attachment_media', download)

    channel, handlers = FakeChannel(), []
    for mid, kind in enumerate(sent, 1):
        message = make_message(message_id=mid, content=kind if kind == 'caption' else '', channel=channel)
        message.attachments = [SimpleNamespace(id=mid, content_type='image/png')] if kind == 'photo' else []
        message.role_mentions = message.author.roles = []
        handlers.append(asyncio.create_task(adapter._handle_message(message)))
    for mid in slow_downloads:
        with suppress(TimeoutError):  # a later message gets its chance to overtake
            await asyncio.wait_for(started.wait(), 1)
        ready[mid].set()
    await asyncio.wait_for(asyncio.gather(*handlers), 30)
    await async_wait_until(lambda: len(ran) == len(sent) and not adapter._background_tasks, timeout=30, what='all turns')
    await asyncio.to_thread(authority.db.close)
    assert ran == [str(mid) for mid in range(1, len(sent) + 1)]


@pytest.mark.asyncio
async def test_photo_does_not_wait_forever_on_text_that_joins_its_batch(monkeypatch, tmp_path):
    """Text still batching when the chat turns busy joins the photo's batch, which waits for the photo."""
    from gateway.session_results import execution_result

    runner, adapter, authority = await _owner(monkeypatch, tmp_path, Board(), auto_thread=False,
                                              free_response_channels=['123'], history_backfill=False)
    adapter._busy_text_debounce_seconds = 0
    adapter._ready_event.set()
    adapter._derive_connect_gates()
    ran = []

    async def turn(event, source, quick_key, run_generation):
        ran.extend(event.message_ids())
        execution_result.get()['result'] = {'final_response': 'ok', 'messages': []}
        return 'ok'
    monkeypatch.setattr(runner, '_handle_message_with_agent', turn)
    monkeypatch.setattr(adapter, '_collect_attachment_media', AsyncMock(return_value=([], [], [], None)))
    text, photo = make_message(message_id=1, content='caption'), make_message(message_id=2, content='')
    photo.attachments = [SimpleNamespace(id=2, content_type='image/png')]
    for message in (text, photo):
        message.role_mentions = message.author.roles = []
    await adapter._handle_message(text)
    adapter._collect_attachment_media.return_value = ['p.png'], ['image/png'], [False], None
    [batched] = adapter._pending_text_batches.values()
    key, other_turn = adapter._source_session_key(batched.source), asyncio.create_task(asyncio.Event().wait())
    adapter._active_sessions[key], adapter._session_tasks[key] = asyncio.Event(), other_turn
    await asyncio.wait_for(adapter._handle_message(photo), 10)
    await async_wait_until(lambda: len(ran) == 2, timeout=10, what='both messages ran')
    other_turn.cancel()
    await asyncio.to_thread(authority.db.close)
