"""Discord history and live delivery through a real isolated native FIFO."""
import asyncio
import datetime as dt
import threading
import time
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
import pytest_asyncio

from gateway.config import Platform
from gateway.platforms.helpers import carry_inbound_dedup
from gateway.session_results import execution_result
from plugins.platforms.discord.recovery import RetryClaim
from tests.gateway.test_discord_missed_message_backfill import DiscordAdapter, FakeChannel, make_message
from tests.gateway.test_discord_receipt_reactions import Board, PNG, _owner
from tests.waiting import async_wait_until


class Channel(FakeChannel):
    async def send(self, content, reference=None, **kwargs):
        message = self.inbound(content, author_id=999)
        message.author.bot = True
        message.reference = reference
        return message

    def inbound(self, content, author_id=42):
        snowflake = ((time.time_ns() // 1_000_000 - 1420070400000) << 22) + len(self._history_messages)
        message = make_message(message_id=snowflake, channel=self, content=content, author_id=author_id)
        message.role_mentions, message.stickers = [], []
        self._history_messages.append(message)
        return message

    async def history(self, *, limit, after, oldest_first):
        if isinstance(after, dt.datetime):
            messages = [m for m in self._history_messages if m.created_at > after]
        else:
            messages = [m for m in self._history_messages if m.id > after.id]
        for message in (messages if oldest_first else messages[::-1])[:limit]:
            yield message


@pytest_asyncio.fixture
async def gateway(tmp_path, monkeypatch):
    # The shared Discord mock otherwise returns a MagicMock for the history cursor's ID.
    monkeypatch.setattr("plugins.platforms.discord.adapter.discord.Object", SimpleNamespace)
    runner, adapter, authority = await _owner(
        monkeypatch, tmp_path, Board(), auto_thread=False, free_response_channels=["123"],
        history_backfill=False, missed_message_backfill={"enabled": True, "channels": ["123"]})
    channel = Channel()
    turns = []

    async def turn(event, source, quick_key, run_generation):
        turns.append(event.text)
        execution_result.get()["result"] = {"final_response": "answered", "messages": []}
        return "answered"

    monkeypatch.setattr(runner, "_handle_message_with_agent", turn)
    runner.config.platforms = {Platform.DISCORD: adapter.config}
    _connect(runner, adapter, channel)
    try:
        yield runner, channel, turns
    finally:
        await _idle(runner, runner.adapters[Platform.DISCORD])
        await asyncio.to_thread(authority.db.close)


def _connect(runner, adapter, channel):
    adapter.gateway_runner = runner
    adapter._derive_connect_gates()
    adapter._client = SimpleNamespace(user=SimpleNamespace(id=999), guilds=[], close=AsyncMock(),
                                      get_channel=lambda _: channel, is_ready=lambda: True)
    adapter._ready_event.set()
    adapter._text_batch_delay_seconds = 0
    adapter._running = True
    # Use real final-delivery bookkeeping even on the first adapter.
    adapter.send = DiscordAdapter.send.__get__(adapter)
    adapter._resolve_channel = AsyncMock(return_value=channel)
    runner.adapters[Platform.DISCORD] = adapter
    runner._wire_adapter_handlers(adapter, busy_text_mode="queue")
    return adapter


def _replace(runner, channel):
    return _connect(runner, DiscordAdapter(runner.config.platforms[Platform.DISCORD]), channel)


async def _idle(runner, adapter):
    await async_wait_until(
        lambda: not adapter._pending_text_batch_tasks and not adapter._background_tasks
        and all(not s.task or s.task.done() for s in runner.session_authority.sessions.values()),
        timeout=15, what="Discord processing and native FIFO to settle")


def _abort(runner, enabled=True):
    sql = ("CREATE TRIGGER abort_input BEFORE INSERT ON session_admissions "
           "BEGIN SELECT RAISE(ABORT, 'failed write'); END" if enabled else "DROP TRIGGER abort_input")
    runner.session_authority.db._execute_write(lambda conn: conn.execute(sql))


@pytest.mark.asyncio
@pytest.mark.parametrize("failure", ["disconnect", "abort"])
async def test_uncommitted_message_recovers_behind_newer_cursor(gateway, failure):
    runner, channel, turns = gateway
    adapter = runner.adapters[Platform.DISCORD]
    message = channel.inbound("first")
    if failure == "abort":
        adapter._client.is_ready = lambda: False
        _abort(runner)
    else:
        adapter._text_batch_delay_seconds = 0.6
    assert await adapter._dispatch_discord_message(message)
    if failure == "disconnect":
        adapter._set_fatal_error("discord_connection_lost", "offline", retryable=True)
        await runner._handle_adapter_fatal_error_impl(adapter)
    await _idle(runner, adapter)
    if failure == "abort":
        _abort(runner, False)
    assert not turns

    replacement = _replace(runner, channel)
    replacement.config.extra["missed_message_backfill"]["limit"] = 1
    newer = channel.inbound("newer")
    assert await replacement._dispatch_discord_message(newer)
    await _idle(runner, replacement)
    assert replacement._discord_recovery_cursor("123") == str(newer.id)
    await replacement._ensure_missed_message_backfill_task()
    await _idle(runner, replacement)
    assert turns == ["newer", "first"]
    assert replacement._discord_recovery_cursor("123") == str(newer.id)
    assert not await replacement._dispatch_discord_message(message)
    again = _replace(runner, channel)
    await again._ensure_missed_message_backfill_task()
    await _idle(runner, again)
    assert turns == ["newer", "first"]


@pytest.mark.asyncio
@pytest.mark.parametrize("failure", ["cancel", "error"])
async def test_first_scan_interrupted_before_handoff_replays_once(gateway, monkeypatch, failure):
    runner, channel, turns = gateway
    adapter = runner.adapters[Platform.DISCORD]
    message = channel.inbound("first scan")
    preparing = asyncio.Event()

    async def interrupt(*args):
        preparing.set()
        if failure == "error":
            raise OSError("preparation failed")
        await asyncio.Event().wait()

    with monkeypatch.context() as patch:
        patch.setattr(adapter, "_prepare_attachments", interrupt)
        scan = adapter._ensure_missed_message_backfill_task()
        await asyncio.wait_for(preparing.wait(), 10)
        if failure == "cancel":
            scan.cancel()
            with pytest.raises(asyncio.CancelledError):
                await scan
            old, adapter = adapter, _replace(runner, channel)
            carry_inbound_dedup(old, adapter)
        else:
            await scan
    assert not turns
    for _ in range(2):
        await adapter._ensure_missed_message_backfill_task()
        await _idle(runner, adapter)
    assert turns == ["first scan"]
    assert not await adapter._dispatch_discord_message(message)


@pytest.mark.asyncio
async def test_cancel_after_recovery_handoff_preserves_duplicate_guard(gateway, monkeypatch):
    runner, channel, turns = gateway
    old = runner.adapters[Platform.DISCORD]
    message = channel.inbound("uncertain")
    handed_off = asyncio.Event()

    async def pending(event):
        handed_off.set()
        await asyncio.Event().wait()

    monkeypatch.setattr(old, "handle_message", pending)
    scan = old._ensure_missed_message_backfill_task()
    await asyncio.wait_for(handed_off.wait(), 10)
    scan.cancel()
    with pytest.raises(asyncio.CancelledError):
        await scan
    fresh = _replace(runner, channel)
    carry_inbound_dedup(old, fresh)
    await fresh._ensure_missed_message_backfill_task()
    await _idle(runner, fresh)
    assert not await fresh._dispatch_discord_message(message)
    assert not turns


@pytest.mark.asyncio
@pytest.mark.parametrize("live_first", [True, False])
async def test_live_replay_racing_backfill_has_one_owner(gateway, monkeypatch, live_first):
    runner, channel, turns = gateway
    adapter = runner.adapters[Platform.DISCORD]
    message = channel.inbound("racing")
    live_results = []
    if live_first:
        async def during_history_lookup(candidate):
            live_results.append(await adapter._dispatch_discord_message(candidate))
            return False
        monkeypatch.setattr(adapter, "_message_has_non_down_bot_response", during_history_lookup)
    else:
        handle = adapter._handle_message

        async def during_dispatch(candidate, **kwargs):
            if kwargs.get("recovered"):
                live_results.append(await adapter._dispatch_discord_message(candidate))
            return await handle(candidate, **kwargs)
        monkeypatch.setattr(adapter, "_handle_message", during_dispatch)

    await adapter._run_missed_message_backfill()
    assert live_results == [live_first]
    await _idle(runner, adapter)
    assert turns == ["racing"]
    assert adapter._discord_message_is_persistently_complete(str(message.id))


@pytest.mark.asyncio
async def test_online_abort_offers_one_resend_without_history_replay(gateway):
    runner, channel, turns = gateway
    adapter = runner.adapters[Platform.DISCORD]
    _abort(runner)
    await adapter._dispatch_discord_message(channel.inbound("original"))
    await _idle(runner, adapter)
    _abort(runner, False)
    notices = [m.content for m in channel._history_messages if m.author.id == 999]
    assert len(notices) == 1 and "send" in notices[0].lower()
    fresh = _replace(runner, channel)
    await fresh._ensure_missed_message_backfill_task()
    await _idle(runner, fresh)
    await fresh._dispatch_discord_message(channel.inbound("manual resend"))
    await _idle(runner, fresh)
    assert turns == ["manual resend"]


@pytest.mark.asyncio
@pytest.mark.parametrize("blocked", ["channel", "sender", "connector", "route", "ledger", "stop"])
async def test_replay_keeps_original_authority_and_current_gates(gateway, monkeypatch, blocked):
    runner, channel, turns = gateway
    old = runner.adapters[Platform.DISCORD]
    old._client.is_ready = lambda: False
    _abort(runner)
    original = channel.inbound("unsaved")
    await old._dispatch_discord_message(original)
    await _idle(runner, old)
    _abort(runner, False)
    assert old._discord_recovery_store.missing("123", 0, 10, 3) == [original.id]
    fresh = _replace(runner, channel)
    if blocked == "channel":
        fresh.config.extra["missed_message_backfill"]["channels"] = []
    elif blocked == "sender":
        monkeypatch.setattr(fresh, "_is_allowed_user", lambda *_a, **_kw: False)
    elif blocked == "connector":
        fresh.config.token = "other-token"
    elif blocked == "route":
        fresh.config.extra["group_sessions_per_user"] = True
    elif blocked == "ledger":
        monkeypatch.setattr(fresh._discord_recovery_store, "call", lambda fn, default=None: default)
    else:
        source = fresh.build_source(chat_id="123", chat_type="group", user_id="42")
        runner._hm_drop_held_input(SimpleNamespace(source=source))
    await fresh._ensure_missed_message_backfill_task()
    await _idle(runner, fresh)
    assert not turns


@pytest.mark.asyncio
async def test_lost_write_receipt_leaves_saved_input_to_fifo(gateway, monkeypatch):
    from gateway.session_native_recovery_routes import recover_after_late_connection
    from hermes_state_runtime import pending_native_admissions

    runner, channel, turns = gateway
    adapter = runner.adapters[Platform.DISCORD]
    authority = runner.session_authority
    write = authority._admit_native_write

    def lose_receipt(**kwargs):
        write(**kwargs)
        raise OSError("lost receipt")

    monkeypatch.setattr(authority, "_admit_native_write", lose_receipt)
    message = channel.inbound("saved")
    await adapter._dispatch_discord_message(message)
    await _idle(runner, adapter)
    assert [row["request_id"] for row in pending_native_admissions(authority.db)] == [str(message.id)]
    assert all("send it again" not in m.content and "/retry" not in m.content for m in channel._history_messages)
    fresh = _replace(runner, channel)
    await fresh._ensure_missed_message_backfill_task()
    assert not turns
    for _ in range(2):
        await recover_after_late_connection(runner)
        await _idle(runner, fresh)
    assert turns == ["saved"]


@pytest.mark.asyncio
async def test_disconnected_batch_recovers_each_input_once(gateway):
    runner, channel, turns = gateway
    old = runner.adapters[Platform.DISCORD]
    old._text_batch_delay_seconds = 10
    old._client.is_ready = lambda: False
    _abort(runner)
    for text in ("first", "second"):
        await old._dispatch_discord_message(channel.inbound(text))
    key, = old._pending_text_batches
    await old._flush_text_batch_now(key)
    old._pending_text_batch_tasks.pop(key).cancel()
    await _idle(runner, old)
    _abort(runner, False)
    assert not turns
    fresh = _replace(runner, channel)
    fresh.config.extra["missed_message_backfill"]["limit"] = 1
    await fresh._dispatch_discord_message(channel.inbound("newer"))
    await _idle(runner, fresh)
    for _ in range(3):
        await fresh._ensure_missed_message_backfill_task()
        await _idle(runner, fresh)
    assert turns == ["newer", "first", "second"]


@pytest.mark.asyncio
async def test_shutdown_during_shielded_write_leaves_the_claim_with_the_fifo(gateway, monkeypatch):
    runner, channel, turns = gateway
    adapter = runner.adapters[Platform.DISCORD]
    authority = runner.session_authority
    write = authority._admit_native_write
    writing, release = threading.Event(), threading.Event()

    def paused(**kwargs):
        writing.set()
        assert release.wait(30)
        return write(**kwargs)

    monkeypatch.setattr(authority, "_admit_native_write", paused)
    message = channel.inbound("committing")
    try:
        await adapter._dispatch_discord_message(message)
        assert await asyncio.to_thread(writing.wait, 15)
        await adapter.cancel_background_tasks()
        await adapter._ensure_missed_message_backfill_task()
        assert not await adapter._dispatch_discord_message(message)
    finally:
        release.set()
    await async_wait_until(lambda: turns, timeout=15, what="shielded write to finish")
    await _idle(runner, adapter)
    fresh = _replace(runner, channel)
    await fresh._ensure_missed_message_backfill_task()
    await _idle(runner, fresh)
    assert turns == ["committing"]


@pytest.mark.asyncio
async def test_known_miss_stays_with_its_profile(gateway, tmp_path):
    from plugins.platforms.discord.recovery import DiscordRecoveryStore

    runner, channel, turns = gateway
    adapter = runner.adapters[Platform.DISCORD]
    adapter._client.is_ready = lambda: False
    _abort(runner)
    original = channel.inbound("unsaved")
    await adapter._dispatch_discord_message(original)
    await _idle(runner, adapter)
    _abort(runner, False)
    assert not turns
    assert adapter._discord_recovery_store.missing("123", 0, 10, 3) == [original.id]
    assert DiscordRecoveryStore(tmp_path / "other").missing("123", 0, 10, 3) == []


def _mark_missing(adapter, message, status="missing"):
    source = adapter.build_source(chat_id="123", chat_type="group", user_id="42")
    route = adapter._retry_route(adapter._source_session_key(source))
    assert adapter._discord_recovery_store.failed_admission([str(message.id)], "123", route, status)
    return route


@pytest.mark.asyncio
@pytest.mark.parametrize("interruption", ["disconnect", "restart", "stop", "exhausted"])
async def test_interrupted_photo_retry_before_admission(gateway, interruption):
    runner, channel, turns = gateway
    adapter = runner.adapters[Platform.DISCORD]
    photo = channel.inbound("retry")
    route = _mark_missing(adapter, photo)
    reading, release = asyncio.Event(), asyncio.Event()

    async def read():
        reading.set()
        await release.wait()
        return PNG

    photo.attachments = [SimpleNamespace(content_type="image/png", read=read)]
    store = adapter._discord_recovery_store
    if interruption == "exhausted":
        adapter.config.extra["missed_message_backfill"]["max_attempts"] = 1
    if interruption == "restart":
        assert store.claim_retry(RetryClaim(str(photo.id)), route, True)
        adapter = _replace(runner, channel)
    else:
        scan = adapter._ensure_missed_message_backfill_task()
        await asyncio.wait_for(reading.wait(), 10)
        if interruption == "stop":
            store.stop_retries(route)
            release.set()
            await scan
        else:
            scan.cancel()
            with pytest.raises(asyncio.CancelledError):
                await scan
    release.set()
    assert not turns
    for _ in range(2):
        await adapter._ensure_missed_message_backfill_task()
        await _idle(runner, adapter)
    assert turns == ([] if interruption in {"stop", "exhausted"} else ["retry"])


@pytest.mark.asyncio
async def test_failed_photo_notice_releases_every_reserved_id(gateway, monkeypatch):
    runner, channel, turns = gateway
    adapter = runner.adapters[Platform.DISCORD]
    photo, caption = channel.inbound("photo"), channel.inbound("caption")
    reading, release = asyncio.Event(), asyncio.Event()

    async def fail():
        reading.set()
        await release.wait()
        raise OSError("offline")

    photo.attachments = [SimpleNamespace(content_type="image/png", read=fail, url="https://example.invalid/p.png")]
    monkeypatch.setattr("plugins.platforms.discord.adapter.cache_image_from_url", AsyncMock(side_effect=OSError()))
    notice = AsyncMock(return_value=SimpleNamespace(success=False))
    monkeypatch.setattr(adapter, "_send_with_retry", notice)
    first = asyncio.create_task(adapter._dispatch_discord_message(photo))
    await asyncio.wait_for(reading.wait(), 10)
    second = asyncio.create_task(adapter._dispatch_discord_message(caption))
    await async_wait_until(lambda: str(caption.id) in adapter._shared_burst_receipts,
                           timeout=10, what="caption reserved")
    release.set()
    await asyncio.gather(first, second)
    await _idle(runner, adapter)
    assert not turns
    notice.assert_awaited_once()
    assert adapter._discord_recovery_store.missing("123", 0, 10, 3) == [photo.id, caption.id]
    assert not any(adapter._dedup.contains(str(m.id)) for m in (photo, caption))


@pytest.mark.asyncio
@pytest.mark.parametrize("status", ["uncertain", "resend", "stopped"])
async def test_lost_claim_never_downloads_or_requests_a_resend(gateway, monkeypatch, status):
    runner, channel, turns = gateway
    adapter = runner.adapters[Platform.DISCORD]
    photo = channel.inbound("blocked")
    _mark_missing(adapter, photo, status)
    read, notice = AsyncMock(), AsyncMock()
    photo.attachments = [SimpleNamespace(content_type="image/png", read=read)]
    monkeypatch.setattr(adapter, "_send_with_retry", notice)
    await adapter._ensure_missed_message_backfill_task()
    await _idle(runner, adapter)
    read.assert_not_awaited()
    notice.assert_not_awaited()
    assert not turns


@pytest.mark.asyncio
async def test_live_text_reserves_order_before_ledger_wait(gateway, monkeypatch):
    runner, channel, turns = gateway
    adapter = runner.adapters[Platform.DISCORD]
    first, second = channel.inbound("first"), channel.inbound("second")
    started, release, overtook = threading.Event(), threading.Event(), threading.Event()
    claim = adapter._discord_recovery_store.claim_retry

    def pause(retry, route, recovered):
        if retry.mid == str(first.id):
            started.set()
            assert release.wait(15)
        else:
            overtook.set()
        return claim(retry, route, recovered)

    monkeypatch.setattr(adapter._discord_recovery_store, "claim_retry", pause)
    one = asyncio.create_task(adapter._dispatch_discord_message(first))
    try:
        assert await asyncio.to_thread(started.wait, 10)
        two = asyncio.create_task(adapter._dispatch_discord_message(second))
        assert await asyncio.to_thread(overtook.wait, 10)
    finally:
        release.set()
    await asyncio.gather(one, two)
    await _idle(runner, adapter)
    assert "\n".join(turns).splitlines() == ["first", "second"]


@pytest.mark.asyncio
@pytest.mark.parametrize("delivered", [True, False])
async def test_photo_retry_respects_resend_notice_result(gateway, monkeypatch, delivered):
    runner, channel, turns = gateway
    adapter = runner.adapters[Platform.DISCORD]
    photo = channel.inbound("retry")
    _mark_missing(adapter, photo)
    photo.attachments = [SimpleNamespace(content_type="image/png", size=2**40)]
    notice = AsyncMock(return_value=SimpleNamespace(success=delivered))
    with monkeypatch.context() as patch:
        patch.setattr(adapter, "_send_with_retry", notice)
        await adapter._ensure_missed_message_backfill_task()
        notice.assert_awaited_once()
    photo.attachments = [SimpleNamespace(content_type="image/png", read=AsyncMock(return_value=PNG))]
    fresh = _replace(runner, channel)
    for _ in range(2):
        await fresh._ensure_missed_message_backfill_task()
        await _idle(runner, fresh)
    assert turns == ([] if delivered else ["retry"])


@pytest.mark.asyncio
async def test_cancellation_while_retry_handoff_is_still_in_worker(gateway, monkeypatch):
    runner, channel, turns = gateway
    adapter = runner.adapters[Platform.DISCORD]
    message = channel.inbound("waiting")
    _mark_missing(adapter, message)
    store = adapter._discord_recovery_store
    finish = store.finish_retry
    prepared, release = threading.Event(), threading.Event()

    def pause(retry, status):
        result = finish(retry, status)
        if status == "queued":
            prepared.set()
            assert release.wait(15)
        return result

    with monkeypatch.context() as patch:
        patch.setattr(store, "finish_retry", pause)
        scan = adapter._ensure_missed_message_backfill_task()
        try:
            assert await asyncio.to_thread(prepared.wait, 10)
            scan.cancel()
        finally:
            release.set()
        with pytest.raises(asyncio.CancelledError):
            await scan
    assert not turns
    await adapter._ensure_missed_message_backfill_task()
    await _idle(runner, adapter)
    assert turns == ["waiting"]


@pytest.mark.asyncio
async def test_double_cancel_during_retry_claim_releases_late_reservation(gateway, monkeypatch):
    runner, channel, turns = gateway
    adapter = runner.adapters[Platform.DISCORD]
    message = channel.inbound("retry")
    _mark_missing(adapter, message)
    store = adapter._discord_recovery_store
    claim = store.claim_retry
    started, release, finished = threading.Event(), threading.Event(), threading.Event()

    def blocked_claim(*args):
        started.set()
        assert release.wait(15)
        result = claim(*args)
        finished.set()
        return result

    with monkeypatch.context() as patch:
        patch.setattr(store, "claim_retry", blocked_claim)
        scan = adapter._ensure_missed_message_backfill_task()
        try:
            assert await asyncio.to_thread(started.wait, 10)
            scan.cancel()
            await asyncio.sleep(0)  # let the scan enter its cancellation handler
            scan.cancel()
            await asyncio.sleep(0)  # deliver the second cancellation before SQLite resumes
            await asyncio.sleep(0)
        finally:
            release.set()
        with pytest.raises(asyncio.CancelledError):
            await scan
        assert await asyncio.to_thread(finished.wait, 10)
    assert store.missing("123", 0, 10, 3) == [message.id]
    assert not turns
    for _ in range(2):
        await adapter._ensure_missed_message_backfill_task()
        await _idle(runner, adapter)
    assert turns == ["retry"]
