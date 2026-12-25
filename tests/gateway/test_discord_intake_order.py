"""Discord messages start turns in the order they were sent, whatever their downloads take.

Real GatewayRunner, DiscordAdapter, SessionAuthority and SQLite; the agent turn, Discord's message
objects and the attachment download are stand-ins.
"""
import asyncio
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from tests.gateway.test_discord_missed_message_backfill import FakeChannel, make_message
from tests.gateway.test_discord_receipt_reactions import Board, PNG, _owner
from tests.waiting import async_wait_until


@pytest.mark.asyncio
@pytest.mark.parametrize('window', [15, 0])
@pytest.mark.parametrize('sent, slow_downloads', [
    (['photo', 'caption'], [1]),
    (['photo', 'photo', 'photo', 'caption'], [2, 1]),
    (['caption', 'photo'], [2]),
])
async def test_turns_start_in_send_order(monkeypatch, tmp_path, sent, slow_downloads, window):
    from gateway.session_results import execution_result

    runner, adapter, authority = await _owner(monkeypatch, tmp_path, Board(), auto_thread=False,
                                              free_response_channels=['123'], history_backfill=False)
    adapter._busy_text_debounce_seconds = window
    adapter._ready_event.set()
    adapter._derive_connect_gates()
    ran, ready = [], {mid: asyncio.Event() for mid in slow_downloads}
    photos = [mid for mid, kind in enumerate(sent, 1) if kind == 'photo']
    reading = set()

    async def turn(event, source, quick_key, run_generation):
        ran.append((event.message_ids(), [Path(path).read_bytes() for path in event.media_urls], event.text))
        execution_result.get()['result'] = {'final_response': 'ok', 'messages': []}
        return 'ok'

    async def read(mid):
        reading.add(mid)
        if mid in ready:
            await ready[mid].wait()
        return PNG + bytes([mid])

    monkeypatch.setattr(runner, '_handle_message_with_agent', turn)

    channel, handlers = FakeChannel(), []
    for mid, kind in enumerate(sent, 1):
        message = make_message(message_id=mid, content=kind if kind == 'caption' else '', channel=channel)
        if kind == 'photo':
            message.attachments = [SimpleNamespace(id=mid, content_type='image/png', read=lambda mid=mid: read(mid))]
        message.role_mentions = message.author.roles = []
        handlers.append(asyncio.create_task(adapter._handle_message(message)))
    await async_wait_until(lambda: reading == set(photos), timeout=10, what='parallel reads')
    for mid in slow_downloads:
        assert not ran
        ready[mid].set()
        await asyncio.sleep(0)
    await asyncio.wait_for(asyncio.gather(*handlers), 30)
    await async_wait_until(lambda: not adapter._background_tasks, timeout=30, what='turn closed')
    await asyncio.to_thread(authority.db.close)
    [(ids, images, text)] = ran
    assert ids == [str(mid) for mid in range(1, len(sent) + 1)]
    assert images == [PNG + bytes([mid]) for mid in photos]
    assert 'caption' in text


@pytest.mark.asyncio
@pytest.mark.parametrize('partial', [False, True])
async def test_missing_photo_refuses_waiting_caption_then_accepts_retry(monkeypatch, tmp_path, partial):
    from gateway.session_results import execution_result

    runner, adapter, authority = await _owner(monkeypatch, tmp_path, Board(), auto_thread=False,
                                              free_response_channels=['123'], history_backfill=False)
    adapter._derive_connect_gates()
    adapter._ready_event.set()
    adapter._busy_text_debounce_seconds = 0
    send = AsyncMock(wraps=adapter.send)
    monkeypatch.setattr(adapter, 'send', send)
    async def respond(*args, **kwargs):
        execution_result.get()['result'] = {'final_response': 'ok', 'messages': []}
        return 'ok'

    turn = AsyncMock(side_effect=respond)
    monkeypatch.setattr(runner, '_handle_message_with_agent', turn)
    monkeypatch.setattr('plugins.platforms.discord.adapter.cache_image_from_url', AsyncMock(side_effect=TimeoutError))
    photo, caption = make_message(message_id=1, content=''), make_message(message_id=2, content='caption')
    for message in (photo, caption):
        message.role_mentions = message.author.roles = []
    if partial:
        photo.attachments.append(SimpleNamespace(content_type='image/png', read=AsyncMock(return_value=PNG)))
    release = asyncio.Event()

    async def fail():
        await release.wait()
        raise OSError('read failed')

    photo.attachments.append(SimpleNamespace(content_type='image/png', read=fail, url='https://example.invalid/p.png'))
    handlers = [asyncio.create_task(adapter._handle_message(message)) for message in (photo, caption)]
    await asyncio.sleep(0)
    release.set()
    assert await asyncio.wait_for(asyncio.gather(*handlers), 10) == [False, False]
    await async_wait_until(lambda: not adapter._background_tasks, timeout=10, what='failed input released')
    turn.assert_not_awaited()
    assert sum('resend' in call.kwargs.get('content', '').lower() for call in send.await_args_list) == 1
    retry = make_message(message_id=3, content='caption')
    retry.role_mentions = retry.author.roles = []
    retry.attachments = [SimpleNamespace(content_type='image/png', read=AsyncMock(return_value=PNG))]
    await asyncio.wait_for(adapter._handle_message(retry), 10)
    await async_wait_until(lambda: not adapter._background_tasks, timeout=10, what='retry closed')
    await asyncio.to_thread(authority.db.close)
    turn.assert_awaited_once()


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
    text, photo = make_message(message_id=1, content='caption'), make_message(message_id=2, content='')
    photo.attachments = [SimpleNamespace(id=2, content_type='image/png', read=AsyncMock(return_value=PNG))]
    for message in (text, photo):
        message.role_mentions = message.author.roles = []
    await adapter._handle_message(text)
    [batched] = adapter._pending_text_batches.values()
    key, other_turn = adapter._source_session_key(batched.source), asyncio.create_task(asyncio.Event().wait())
    adapter._active_sessions[key], adapter._session_tasks[key] = asyncio.Event(), other_turn
    await asyncio.wait_for(adapter._handle_message(photo), 10)
    await async_wait_until(lambda: not adapter._background_tasks, timeout=10, what='turn closed')
    other_turn.cancel()
    await asyncio.gather(other_turn, return_exceptions=True)
    await asyncio.to_thread(authority.db.close)
    assert ran == ['1', '2']
