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
from tests.gateway.test_discord_receipt_reactions import Board, PNG, _adapter, _owner
from tests.waiting import async_wait_until

RESEND = ("I couldn’t download all the photos. Nothing in this group was processed. "
          "Please resend everything, including the photos and any accompanying messages.")


@pytest.mark.asyncio
@pytest.mark.parametrize('window', [15, 0])
@pytest.mark.parametrize('sent, slow_downloads', [
    (['photo', 'caption'], [1]),
    (['photo', 'photo', 'photo', 'caption'], [2, 1]),
    (['caption', 'photo'], [2]),
    (['mixed', 'draft', 'photo', 'caption'], [1]),
])
async def test_turns_start_in_send_order(monkeypatch, tmp_path, sent, slow_downloads, window):
    from gateway.session_results import execution_result

    runner, adapter, authority = await _owner(monkeypatch, tmp_path, Board(), auto_thread=False,
                                              free_response_channels=['123'], history_backfill=False)
    adapter._busy_text_debounce_seconds = window
    adapter._ready_event.set()
    adapter._derive_connect_gates()
    ran, ready = [], {mid: asyncio.Event() for mid in slow_downloads}
    photos = [mid for mid, kind in enumerate(sent, 1) if kind in ('photo', 'mixed')]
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
    private_read = AsyncMock(return_value=PNG + b'private')
    for mid, kind in enumerate(sent, 1):
        message = make_message(message_id=mid, content=kind if kind == 'caption' else '', channel=channel)
        if kind in ('mixed', 'draft'):
            private = SimpleNamespace(content_type='image/png', read=private_read)
            message.message_snapshots = [SimpleNamespace(content='/Draft: private', attachments=[private])]
        if mid in photos:
            photo = SimpleNamespace(id=mid, content_type='image/png', read=lambda mid=mid: read(mid))
            if kind == 'mixed':
                message.message_snapshots.append(SimpleNamespace(content='Drafting a plan', attachments=[photo]))
            else:
                message.attachments = [photo]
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
    assert ids == [str(mid) for mid, kind in enumerate(sent, 1) if kind != 'draft']
    private_read.assert_not_awaited()
    if 'mixed' in sent:
        assert 'private' not in text
        assert text.index('Drafting a plan') < text.index('caption')
    assert images == [PNG + bytes([mid]) for mid in photos]
    assert 'caption' in text


@pytest.mark.asyncio
async def test_document_wait_does_not_spend_the_photo_budget(tmp_path, monkeypatch):
    adapter = _adapter(Board())
    # A zero timeout cancels on the next yield. Only the document needs to wait.
    monkeypatch.setattr(adapter, 'PHOTO_PREPARATION_TIMEOUT', 0)
    image = tmp_path / 'photo.png'
    image.write_bytes(PNG)
    monkeypatch.setattr(adapter, '_cache_discord_image', AsyncMock(return_value=str(image)))
    photo = SimpleNamespace(content_type='image/png')
    document = SimpleNamespace(content_type='text/plain', filename='note.txt', size=4,
                               read=lambda: asyncio.sleep(0, result=b'note'))
    media = await adapter._prepare_attachments([photo, document], 1)
    assert media is not None
    urls, _, _, _ = media
    assert [Path(path).read_bytes() for path in urls] == [PNG, b'note']


@pytest.mark.asyncio
@pytest.mark.parametrize('failure', ['both', 'partial', 'timeout', 'oversize'])
async def test_missing_photo_refuses_waiting_caption_then_accepts_retry(monkeypatch, tmp_path, failure):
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
    download = AsyncMock(side_effect=OSError('URL unavailable'))
    monkeypatch.setattr('plugins.platforms.discord.adapter.cache_image_from_url', download)
    photo, caption = make_message(message_id=1, content=''), make_message(message_id=2, content='caption')
    for message in (photo, caption):
        message.role_mentions = message.author.roles = []
    if failure == 'partial':
        photo.attachments.append(SimpleNamespace(content_type='image/png', read=AsyncMock(return_value=PNG)))
    release = asyncio.Event()

    async def fail():
        await release.wait()
        raise OSError('read failed')

    attachment = SimpleNamespace(content_type='image/png', read=AsyncMock(side_effect=fail),
                                 url='https://example.invalid/p.png')
    if failure == 'timeout':
        monkeypatch.setattr(adapter, 'PHOTO_PREPARATION_TIMEOUT', 0)
    elif failure == 'oversize':
        attachment.size = 2**40
    photo.attachments.append(attachment)
    if failure == 'oversize':
        # A size refusal can happen synchronously. Start with text still in the idle buffer.
        await adapter._handle_message(caption)
        [pending] = adapter._pending_text_batches.values()
        assert pending.message_ids() == ['2']
        [timer] = adapter._pending_text_batch_tasks.values()
        messages = [photo]
    else:
        messages = [photo, caption]
    handlers = [asyncio.create_task(adapter._handle_message(message)) for message in messages]
    await asyncio.sleep(0)
    release.set()
    assert await asyncio.wait_for(asyncio.gather(*handlers), 10) == [False] * len(messages)
    if failure == 'oversize':
        assert not adapter._pending_text_batches
        await asyncio.wait_for(timer, 10)
        assert not adapter._pending_text_batch_tasks
    await async_wait_until(lambda: not adapter._background_tasks, timeout=10, what='failed input released')
    turn.assert_not_awaited()
    assert [call.kwargs['content'] for call in send.await_args_list] == [RESEND]
    if failure in ('timeout', 'oversize'):
        download.assert_not_awaited()
    else:
        download.assert_awaited_once()
    if failure == 'oversize':
        attachment.read.assert_not_awaited()
    if failure == 'timeout':
        monkeypatch.setattr(adapter, 'PHOTO_PREPARATION_TIMEOUT', 120)
    retry = make_message(message_id=3, content='caption')
    retry.role_mentions = retry.author.roles = []
    retry.attachments = [SimpleNamespace(content_type='image/png', read=AsyncMock(return_value=PNG))]
    await asyncio.wait_for(adapter._handle_message(retry), 10)
    await async_wait_until(lambda: not adapter._background_tasks, timeout=10, what='retry closed')
    await asyncio.to_thread(authority.db.close)
    turn.assert_awaited_once()
    assert turn.await_args.args[0].message_ids() == ['3']


@pytest.mark.asyncio
@pytest.mark.parametrize('available', [True, False])
async def test_url_fallback_preserves_separate_reply_and_other_chat(monkeypatch, tmp_path, available):
    from gateway.session_results import execution_result

    runner, adapter, authority = await _owner(monkeypatch, tmp_path, Board(), auto_thread=False,
                                              free_response_channels=['123', '456'], history_backfill=False)
    adapter._derive_connect_gates()
    adapter._ready_event.set()
    adapter._busy_text_debounce_seconds = 15
    adapter._text_batch_delay_seconds = 0
    started, release = asyncio.Event(), asyncio.Event()
    ran = []

    async def turn(event, *args, **kwargs):
        ran.append((event.message_ids(), event.reply_to_message_id, [Path(p).read_bytes() for p in event.media_urls]))
        execution_result.get()['result'] = {'final_response': 'ok', 'messages': []}
        return 'ok'

    async def fallback(url, *, ext):
        started.set()
        await release.wait()
        if not available:
            raise OSError('unavailable')
        image = tmp_path / 'downloaded.png'
        image.write_bytes(PNG)
        return str(image)

    monkeypatch.setattr(runner, '_handle_message_with_agent', turn)
    download = AsyncMock(side_effect=fallback)
    monkeypatch.setattr('plugins.platforms.discord.adapter.cache_image_from_url', download)
    send = AsyncMock(wraps=adapter.send)
    monkeypatch.setattr(adapter, 'send', send)
    photo, caption, separate = [make_message(message_id=i, content=t)
                                for i, t in enumerate(['', 'caption', 'separate'], 1)]
    other = make_message(message_id=4, content='other', channel=FakeChannel(456))
    for message in (photo, caption, separate, other):
        message.role_mentions = message.author.roles = []
    for message, target in ((photo, 101), (separate, 102)):
        message.reference = SimpleNamespace(message_id=target, resolved=SimpleNamespace(content=str(target)))
    read = AsyncMock(side_effect=OSError('authenticated read failed'))
    photo.attachments = [SimpleNamespace(content_type='image/png', read=read, url='https://example.invalid/p.png')]
    first = asyncio.create_task(adapter._handle_message(photo))
    await asyncio.wait_for(started.wait(), 10)
    read.assert_awaited_once()
    waiting = [asyncio.create_task(adapter._handle_message(m)) for m in (caption, separate)]
    await adapter._handle_message(other)
    await async_wait_until(lambda: bool(ran), timeout=30, what='independent chat')
    assert ran == [(['4'], None, [])]
    release.set()
    await asyncio.wait_for(asyncio.gather(first, *waiting), 20)
    await async_wait_until(lambda: not adapter._background_tasks, timeout=20, what='both chats closed')
    await asyncio.to_thread(authority.db.close)
    download.assert_awaited_once()
    notices = [c.kwargs.get('content') for c in send.await_args_list if 'resend' in c.kwargs.get('content', '')]
    assert notices == ([] if available else [RESEND])
    assert ran[1:] == ([(['1', '2'], '101', [PNG])] if available else []) + [(['3'], '102', [])]


@pytest.mark.asyncio
async def test_capture_refusal_is_distinct_from_trust_refusal(tmp_path):
    from gateway.platforms.event import MessageEvent
    from gateway.session_ingress import admit_message
    from gateway.session_ingress_media import capture_native_media
    from hermes_state_runtime import RuntimeStoreError

    event = MessageEvent(text='caption', source=SimpleNamespace(), message_id='1',
                         media_urls=[str(tmp_path / 'missing.png')], media_types=['image/png'])
    authority = SimpleNamespace(runner=SimpleNamespace(),
                                admit_native=AsyncMock(side_effect=RuntimeStoreError('invalid_params')))
    generic = await admit_message(authority, event)
    assert 'refused' in generic and 'attachments' not in generic and 'resend' not in generic
    authority.admit_native.side_effect = lambda event: capture_native_media(event.media_urls)
    assert 'resend' in await admit_message(authority, event)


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
