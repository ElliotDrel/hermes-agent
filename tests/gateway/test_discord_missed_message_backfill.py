"""Tests for Discord missed-message startup backfill."""

import asyncio
import datetime as dt
import sys
from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from gateway.config import PlatformConfig
from gateway.platforms.event import MessageEvent, MessageType, ProcessingOutcome


def _ensure_discord_mock():
    if "discord" in sys.modules and hasattr(sys.modules["discord"], "__file__"):
        return

    discord_mod = MagicMock()
    discord_mod.Intents.default.return_value = MagicMock()
    discord_mod.Client = MagicMock
    discord_mod.File = MagicMock
    discord_mod.DMChannel = type("DMChannel", (), {})
    discord_mod.Thread = type("Thread", (), {})
    discord_mod.ForumChannel = type("ForumChannel", (), {})
    discord_mod.ui = SimpleNamespace(View=object, button=lambda *a, **k: (lambda fn: fn), Button=object)
    discord_mod.ButtonStyle = SimpleNamespace(success=1, primary=2, secondary=2, danger=3, green=1, grey=2, blurple=2, red=3)
    discord_mod.Color = SimpleNamespace(orange=lambda: 1, green=lambda: 2, blue=lambda: 3, red=lambda: 4, purple=lambda: 5)
    discord_mod.Interaction = object
    discord_mod.Embed = MagicMock
    discord_mod.Object = lambda *, id: SimpleNamespace(id=id)
    discord_mod.app_commands = SimpleNamespace(
        describe=lambda **kwargs: (lambda fn: fn),
        choices=lambda **kwargs: (lambda fn: fn),
        Choice=lambda **kwargs: SimpleNamespace(**kwargs),
    )

    ext_mod = MagicMock()
    commands_mod = MagicMock()
    commands_mod.Bot = MagicMock
    ext_mod.commands = commands_mod

    sys.modules.setdefault("discord", discord_mod)
    sys.modules.setdefault("discord.ext", ext_mod)
    sys.modules.setdefault("discord.ext.commands", commands_mod)


_ensure_discord_mock()

import discord
from plugins.platforms.discord.adapter import (
    DiscordAdapter,
    _apply_yaml_config,
)


class FakeChannel:
    def __init__(self, channel_id=123, history_messages=None, parent_id=None):
        self.id = channel_id
        self.parent_id = parent_id
        self.name = "wiki-inbox"
        self.guild = SimpleNamespace(id=777, name="emo")
        self.topic = None
        self._history_messages = list(history_messages or [])

    def history(self, **kwargs):
        async def _gen():
            for message in self._history_messages:
                yield message

        return _gen()


@pytest.fixture
def adapter(monkeypatch, tmp_path):
    monkeypatch.setenv("HERMES_HOME", str(tmp_path))
    config = PlatformConfig(enabled=True, token="fake-token")
    adapter = DiscordAdapter(config)
    bot_user = SimpleNamespace(id=999, bot=True, display_name="Hermes", name="hermes")
    adapter._client = SimpleNamespace(user=bot_user, get_channel=lambda _id: None)
    adapter._ready_event.set()
    adapter._handle_message = AsyncMock(return_value=True)
    monkeypatch.setenv("DISCORD_MISSED_MESSAGE_BACKFILL", "true")
    monkeypatch.setenv("DISCORD_ALLOW_ALL_USERS", "true")
    return adapter


def make_message(*, message_id=1, author_id=42, content="please ingest", reactions=None, channel=None, mentions=None):
    channel = channel or FakeChannel()
    return SimpleNamespace(
        id=message_id,
        content=content,
        reactions=list(reactions or []),
        author=SimpleNamespace(id=author_id, bot=False, display_name="Emo", name="emo"),
        channel=channel,
        guild=getattr(channel, "guild", None),
        created_at=datetime.now(dt.UTC),
        attachments=[],
        mentions=list(mentions or []),
        reference=None,
        type=discord.MessageType.default,
    )


def make_bot_message(*, message_id=1, content="please ingest", channel=None, mentions=None):
    message = make_message(
        message_id=message_id,
        content=content,
        channel=channel,
        mentions=mentions,
    )
    message.author.bot = True
    return message


@pytest.mark.asyncio
async def test_configured_bot_sender_is_left_for_shared_ingress_policy(adapter, monkeypatch):
    bot_user = adapter._client.user
    monkeypatch.setenv("DISCORD_ALLOW_BOTS", "mentions")
    message = make_bot_message(
        message_id=98,
        content=f"<@{bot_user.id}> run this",
        mentions=[bot_user],
    )

    assert await adapter._should_backfill_discord_message(message) is True


@pytest.mark.asyncio
async def test_should_not_backfill_message_with_non_down_bot_response(adapter):
    bot_reply = SimpleNamespace(
        id=2,
        content="Done — captured it.",
        author=SimpleNamespace(id=999, bot=True),
        reference=SimpleNamespace(message_id=1),
        created_at=datetime.now(dt.UTC),
    )
    channel = FakeChannel(history_messages=[bot_reply])
    message = make_message(message_id=1, channel=channel)

    assert await adapter._should_backfill_discord_message(message) is False


@pytest.mark.asyncio
async def test_parent_channel_unreferenced_bot_message_does_not_suppress_backfill(adapter):
    unrelated_bot_post = SimpleNamespace(
        id=2,
        content="Done — captured a different item.",
        author=SimpleNamespace(id=999, bot=True),
        reference=None,
        created_at=datetime.now(dt.UTC),
    )
    channel = FakeChannel(history_messages=[unrelated_bot_post])
    message = make_message(message_id=1, channel=channel)

    assert await adapter._should_backfill_discord_message(message) is True


@pytest.mark.asyncio
async def test_thread_unreferenced_bot_message_does_not_mask_request(adapter):
    bot_post = SimpleNamespace(
        id=2,
        content="Done — captured a different request.",
        author=SimpleNamespace(id=999, bot=True),
        reference=None,
        created_at=datetime.now(dt.UTC),
    )
    thread = FakeChannel(channel_id=456, parent_id=123, history_messages=[bot_post])
    message = make_message(message_id=1, channel=thread)

    assert await adapter._should_backfill_discord_message(message) is True


@pytest.mark.asyncio
async def test_backfills_when_only_down_notice_exists(adapter):
    down_notice = SimpleNamespace(
        id=2,
        content="The agent is down right now.",
        author=SimpleNamespace(id=999, bot=True),
        reference=SimpleNamespace(message_id=1),
        created_at=datetime.now(dt.UTC),
    )
    channel = FakeChannel(history_messages=[down_notice])
    message = make_message(message_id=1, channel=channel)

    assert await adapter._should_backfill_discord_message(message) is True


@pytest.mark.asyncio
async def test_generic_unavailable_response_counts_as_completed(adapter):
    bot_reply = SimpleNamespace(
        id=2,
        content="That package is unavailable on this platform.",
        author=SimpleNamespace(id=999, bot=True),
        reference=SimpleNamespace(message_id=1),
        created_at=datetime.now(dt.UTC),
    )
    channel = FakeChannel(history_messages=[bot_reply])
    message = make_message(message_id=1, channel=channel)

    assert await adapter._should_backfill_discord_message(message) is False


@pytest.mark.asyncio
async def test_run_backfill_dispatches_unaddressed_messages(adapter, monkeypatch):
    bot_user = adapter._client.user
    message = make_message(
        message_id=1,
        content=f"<@{bot_user.id}> please ingest",
        mentions=[bot_user],
    )

    async def fake_candidates(_channels):
        yield message

    monkeypatch.setenv("DISCORD_MISSED_MESSAGE_BACKFILL_CHANNELS", "123")
    monkeypatch.setattr(adapter, "_iter_missed_message_backfill_candidates", fake_candidates)
    monkeypatch.setattr(adapter, "_should_backfill_discord_message", AsyncMock(return_value=True))
    monkeypatch.setattr(adapter, "_missed_message_backfill_max_dispatches", lambda: 10)
    monkeypatch.setattr(adapter, "_missed_message_backfill_channels", lambda: {"123"})
    monkeypatch.setattr("asyncio.sleep", AsyncMock())

    await adapter._run_missed_message_backfill()

    adapter._handle_message.assert_awaited_once_with(
        message,
        role_authorized=False,
        recovered=True,
    )


@pytest.mark.asyncio
async def test_repeated_ready_coalesces_instead_of_cancelling_active_recovery(adapter):
    started = asyncio.Event()
    release = asyncio.Event()

    async def slow_recovery():
        started.set()
        await release.wait()

    first = asyncio.create_task(slow_recovery())
    adapter._missed_message_backfill_task = first
    await started.wait()

    second = adapter._ensure_missed_message_backfill_task()

    assert second is first
    assert first.cancelled() is False
    release.set()
    await first


@pytest.mark.asyncio
async def test_recovered_mention_reuses_live_auth_and_mention_gates(adapter, monkeypatch):
    bot_user = adapter._client.user
    monkeypatch.delenv("DISCORD_ALLOW_ALL_USERS", raising=False)
    denied = make_message(
        message_id=1,
        author_id=41,
        content=f"<@{bot_user.id}> denied",
        mentions=[bot_user],
    )
    allowed = make_message(
        message_id=2,
        content=f"<@{bot_user.id}> allowed",
        mentions=[bot_user],
    )

    monkeypatch.setattr(
        adapter,
        "_is_allowed_user",
        lambda user_id, *_a, **_kw: user_id == str(allowed.author.id),
    )

    assert await adapter._dispatch_recovered_message(denied) is False
    assert await adapter._dispatch_recovered_message(allowed) is True
    adapter._handle_message.assert_awaited_once_with(
        allowed,
        role_authorized=False,
        recovered=True,
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("accepted", [True, False], ids=["accepted", "refused"])
async def test_recovered_dispatch_reports_the_gateways_admission_verdict(adapter, monkeypatch, accepted):
    """Recovery counts a message as dispatched only when the gateway accepted it: a refused one
    (draining, capacity, an unresolved identity) must not use up the scan's dispatch budget."""
    del adapter._handle_message  # the real Discord ingress path, down to the base admission
    monkeypatch.setenv("DISCORD_AUTO_THREAD", "false")
    bot_user = adapter._client.user

    async def admit(event):
        event._gateway_accepted = accepted
    monkeypatch.setattr(adapter, "handle_message", admit)
    message = make_message(message_id=5, content=f"<@{bot_user.id}> hi", mentions=[bot_user])
    message.message_snapshots = []
    assert await adapter._dispatch_recovered_message(message) is accepted


def test_missed_message_backfill_config_stays_per_adapter():
    first_extra = _apply_yaml_config(
        {},
        {
            "missed_message_backfill": {
                "enabled": True,
                "channels": ["111"],
                "window_seconds": 60,
                "limit": 5,
                "max_dispatches": 2,
            }
        },
    )
    second_extra = _apply_yaml_config(
        {},
        {
            "missed_message_backfill": {
                "enabled": False,
                "channels": ["222"],
                "window_seconds": 120,
                "limit": 6,
                "max_dispatches": 3,
            }
        },
    )

    first = DiscordAdapter(PlatformConfig(enabled=True, token="one", extra=first_extra or {}))
    second = DiscordAdapter(PlatformConfig(enabled=True, token="two", extra=second_extra or {}))

    assert first._missed_message_backfill_enabled() is True
    assert first._missed_message_backfill_channels() == {"111"}
    assert first._missed_message_backfill_window_seconds() == 60
    assert first._missed_message_backfill_limit() == 5
    assert first._missed_message_backfill_max_dispatches() == 2
    assert second._missed_message_backfill_enabled() is False
    assert second._missed_message_backfill_channels() == {"222"}
    assert second._missed_message_backfill_window_seconds() == 120
    assert second._missed_message_backfill_limit() == 6
    assert second._missed_message_backfill_max_dispatches() == 3


def test_explicit_empty_backfill_channel_list_disables_the_scan(monkeypatch):
    """``channels: []`` is the operator saying "scan nothing" — it must not fall through to the
    allowed ∪ free-response default (which would scan channels they disabled). The default
    ``channels: ""`` still falls through."""
    monkeypatch.setenv("DISCORD_ALLOWED_CHANNELS", "555")
    explicit = DiscordAdapter(PlatformConfig(
        enabled=True, token="one", extra={"missed_message_backfill": {"enabled": True, "channels": []}}))
    assert explicit._missed_message_backfill_channels() == set()
    default = DiscordAdapter(PlatformConfig(
        enabled=True, token="two", extra={"missed_message_backfill": {"enabled": True, "channels": ""}}))
    assert "555" in default._missed_message_backfill_channels()


def test_recovery_ledger_prunes_expired_rows(adapter):
    old = (datetime.now(dt.UTC) - dt.timedelta(days=31)).isoformat()

    def insert_old_rows(conn):
        conn.execute(
            "INSERT INTO discord_messages "
            "(message_id, status, updated_at) VALUES ('old-message', 'responded', ?)",
            (old,),
        )
        conn.execute(
            "INSERT INTO discord_recovery_scans "
            "(scan_id, started_at, completed_at, status, channels, window_seconds, limit_count) "
            "VALUES ('old-scan', ?, ?, 'success', '[]', 3600, 10)",
            (old, old),
        )

    adapter._with_discord_recovery_db(insert_old_rows)
    adapter._discord_recovery_store._initialized = False
    adapter._with_discord_recovery_db(lambda _conn: None)

    def count_old(conn):
        messages = conn.execute(
            "SELECT COUNT(*) FROM discord_messages WHERE message_id='old-message'"
        ).fetchone()[0]
        scans = conn.execute(
            "SELECT COUNT(*) FROM discord_recovery_scans WHERE scan_id='old-scan'"
        ).fetchone()[0]
        return messages, scans

    assert adapter._with_discord_recovery_db(count_old) == (0, 0)


@pytest.mark.asyncio
async def test_send_offloads_final_delivery_ledger_write(adapter, monkeypatch):
    channel = FakeChannel(channel_id=123)
    channel.send = AsyncMock(return_value=SimpleNamespace(id=9011))
    channel.fetch_message = AsyncMock()
    adapter._client.get_channel = lambda _channel_id: channel

    def slow_record(**_kwargs):
        import time
        time.sleep(0.1)

    monkeypatch.setattr(adapter, "_record_discord_response", slow_record)
    sending = asyncio.create_task(
        adapter.send(
            "123",
            "done",
            reply_to="104",
            metadata={"notify": True},
        )
    )
    await asyncio.sleep(0.01)

    assert sending.done() is False
    assert (await sending).success is True


def test_final_delivery_remains_complete_after_processing_hook(adapter):
    message = make_message(message_id=91)
    event = MessageEvent(
        text=message.content,
        message_type=MessageType.TEXT,
        raw_message=message,
        message_id=str(message.id),
    )

    adapter._record_discord_processing_start(event, emoji_ack=False)
    adapter._record_discord_response(
        reply_to="91",
        result=SimpleNamespace(success=True, message_id="9004"),
        content="Done",
        final=True,
    )
    adapter._record_discord_processing_complete(event, ProcessingOutcome.SUCCESS)

    assert adapter._discord_message_is_persistently_complete("91") is True


@pytest.mark.asyncio
async def test_unthreaded_final_reply_records_recovery_completion(adapter):
    """The ledger anchor must survive reply_to_mode=off's visual suppression."""
    adapter._reply_to_mode = "off"
    channel = FakeChannel(channel_id=123)
    channel.send = AsyncMock(return_value=SimpleNamespace(id=9005))
    adapter._client.get_channel = lambda _channel_id: channel
    message = make_message(message_id=92, channel=channel)
    adapter._record_discord_message_seen(message, status="processing")

    result = await adapter.send(
        "123",
        "Done",
        metadata={"notify": True, "reply_to_message_id": "92"},
    )

    assert result.success is True
    assert channel.send.await_args.kwargs["reference"] is None
    assert adapter._discord_message_is_persistently_complete("92") is True


@pytest.mark.asyncio
async def test_iter_candidates_keeps_latest_messages_when_window_exceeds_limit(adapter, monkeypatch):
    class RealisticChannel(FakeChannel):
        def history(self, **kwargs):
            async def _gen():
                messages = list(self._history_messages)
                if not kwargs["oldest_first"]:
                    messages.reverse()
                for message in messages[:kwargs["limit"]]:
                    yield message

            return _gen()

    channel = RealisticChannel(
        channel_id=123,
        history_messages=[
            make_message(message_id=1),
            make_message(message_id=2),
            make_message(message_id=3),
            make_message(message_id=4),
        ],
    )
    adapter._client.get_channel = lambda _channel_id: channel
    monkeypatch.setattr(adapter, "_missed_message_backfill_limit", lambda: 3)

    got = []
    async for msg in adapter._iter_missed_message_backfill_candidates({"123"}):
        got.append(msg.id)

    assert got == [2, 3, 4]


@pytest.mark.asyncio
async def test_iter_candidates_skips_obfuscated_channel_on_explicit_ids(adapter, monkeypatch):
    """A channel the bot lost VIEW_CHANNEL on (Discord obfuscation) is dropped even when
    listed by explicit id — history reads on it always fail (#90154)."""
    from gateway.platforms.helpers import DISCORD_CHANNEL_OBFUSCATED_FLAG

    visible = FakeChannel(channel_id=1, history_messages=[make_message(message_id=11)])
    hidden = FakeChannel(channel_id=2, history_messages=[make_message(message_id=22)])
    hidden.name = "___hidden___"
    hidden.flags = SimpleNamespace(value=DISCORD_CHANNEL_OBFUSCATED_FLAG)
    adapter._client.get_channel = lambda channel_id: {1: visible, 2: hidden}[channel_id]

    got = [msg.id async for msg in adapter._iter_missed_message_backfill_candidates({"1", "2"})]

    assert got == [11]


def test_success_outcome_completes_row_without_reply_anchor(adapter):
    """A delivered final with no Discord reply anchor (reply_to_mode=off, streamed edit, media-only
    reply) must still complete the ledger row, or backfill re-dispatches it on every reconnect."""
    message = make_message(message_id=93)
    event = MessageEvent(text=message.content, message_type=MessageType.TEXT, raw_message=message, message_id="93")

    adapter._record_discord_processing_start(event, emoji_ack=False)
    adapter._record_discord_processing_complete(event, ProcessingOutcome.SUCCESS)
    assert adapter._discord_message_is_persistently_complete("93") is True

    failed = make_message(message_id=94)
    failed_event = MessageEvent(text=failed.content, message_type=MessageType.TEXT, raw_message=failed, message_id="94")
    adapter._record_discord_processing_start(failed_event, emoji_ack=False)
    adapter._record_discord_processing_complete(failed_event, ProcessingOutcome.FAILURE)
    assert adapter._discord_message_is_persistently_complete("94") is False


@pytest.mark.asyncio
async def test_redispatch_of_one_message_is_bounded(adapter, monkeypatch):
    """A row that never completes is dispatched at most max_attempts times across scans, and a scan
    must not erase the in-flight claim of a dispatch that has not finished yet."""
    bot_user = adapter._client.user
    message = make_message(message_id=95, content=f"<@{bot_user.id}> please ingest", mentions=[bot_user])

    async def fake_candidates(_channels):
        yield message

    monkeypatch.setattr(adapter, "_iter_missed_message_backfill_candidates", fake_candidates)
    monkeypatch.setattr(adapter, "_missed_message_backfill_channels", lambda: {"123"})
    monkeypatch.setattr(adapter, "_missed_message_backfill_max_attempts", lambda: 2)

    # Dispatch leaves the row 'processing' (turn still running): back-to-back scans re-offer it.
    async def dispatch_and_stay_processing(msg, **_kwargs):
        adapter._record_discord_message_seen(msg, status="processing")
        return True

    adapter._handle_message = AsyncMock(side_effect=dispatch_and_stay_processing)
    for _ in range(3):
        adapter._dedup.discard("95")
        await adapter._run_missed_message_backfill()
    assert adapter._handle_message.await_count == 1  # active claim survives the scan's 'discovered' write

    # Claim expired (turn died): the lifetime cap still bounds total re-dispatch.
    def _expire(conn):
        conn.execute("UPDATE discord_messages SET status='failed' WHERE message_id='95'")
    adapter._with_discord_recovery_db(_expire)
    adapter._handle_message = AsyncMock(return_value=True)
    for _ in range(4):
        adapter._dedup.discard("95")
        await adapter._run_missed_message_backfill()
        adapter._with_discord_recovery_db(_expire)
    assert adapter._handle_message.await_count == 1  # attempts: 1 (above) + 1 == max_attempts


@pytest.mark.asyncio
async def test_live_reply_during_a_scan_does_not_hide_an_older_missed_message(adapter, monkeypatch):
    """The scan walks channels one after another. A live message answered in a channel it has not
    reached yet must not move that channel's cursor past the message missed before it."""
    from gateway.platforms.base import SendResult

    class History(FakeChannel):
        def history(self, *, after, **_kwargs):
            floor = 0 if isinstance(after, dt.datetime) else after.id

            async def _gen():
                if self.id == 1:  # still reading the first channel: the live turn finishes now
                    adapter._record_discord_message_seen(live, status="processing")
                    await asyncio.to_thread(adapter._record_discord_response, reply_to=str(live.id), final=True,
                                            result=SendResult(success=True, message_id="1"), content="done")
                for message in self._history_messages:
                    if message.id > floor:
                        yield message
            return _gen()

    now = (int(datetime.now(dt.UTC).timestamp() * 1000) - 1420070400000) << 22
    second = History(channel_id=2)
    missed, live = (make_message(message_id=now + i, channel=second) for i in (1, 2))
    second._history_messages = [live, missed]  # Discord returns the newest first
    channels = {1: History(channel_id=1), 2: second}
    adapter._client.get_channel = channels.get
    monkeypatch.setenv("DISCORD_REQUIRE_MENTION", "false")
    monkeypatch.setattr(adapter, "_missed_message_backfill_channels", lambda: {"1", "2"})

    await adapter._ensure_missed_message_backfill_task()

    assert [call.args[0].id for call in adapter._handle_message.await_args_list] == [missed.id]


@pytest.mark.asyncio
@pytest.mark.parametrize("ending", ["failed", "cancelled", "dispatch_cap", "complete"])
async def test_only_a_full_scan_lets_a_reply_move_the_recovery_cursor(adapter, monkeypatch, ending):
    """A scan that ended early leaves missed messages behind; a reply in their channel must not
    hide them from the next scan."""
    from gateway.platforms.base import SendResult

    async def dispatch(*_args, **_kwargs):
        if ending == "failed":
            raise RuntimeError("dispatch failed")
        if ending == "cancelled":
            raise asyncio.CancelledError
        return True

    first, live = _mentioned(adapter, 301), _mentioned(adapter, 303)  # 302 was never reached
    _merged_backfill_adapter(adapter, monkeypatch, [first])
    monkeypatch.setattr(adapter, "_missed_message_backfill_max_dispatches", lambda: 1 if ending == "dispatch_cap" else 9)
    adapter._handle_message = dispatch
    await asyncio.wait({adapter._ensure_missed_message_backfill_task()})

    adapter._record_discord_message_seen(live, status="processing")
    adapter._record_discord_response(
        reply_to="303", result=SendResult(success=True, message_id="1"), content="done", final=True)

    assert adapter._discord_recovery_cursor("123") == ("303" if ending == "complete" else None)


@pytest.mark.asyncio
@pytest.mark.parametrize("ending", ["history_error", "scan_limit", "channel_error", "archive_error"])
async def test_partial_scan_keeps_cursor_for_next_reconnect(adapter, ending):
    from gateway.platforms.base import SendResult

    class Partial(FakeChannel):
        def history(self, **kwargs):
            if ending == "history_error":
                raise OSError("history unavailable")
            return super().history(**kwargs)

        def archived_threads(self, **kwargs):
            if ending == "archive_error":
                raise OSError("archive unavailable")
            return FakeChannel().history()

    channel = Partial()
    if ending == "scan_limit":
        channel._history_messages = [make_message(author_id=999)]
    adapter._client.get_channel = lambda _: None if ending == "channel_error" else channel
    adapter.config.extra["missed_message_backfill"] = {"enabled": True, "channels": ["123"], "limit": 1}
    await adapter._ensure_missed_message_backfill_task()
    adapter._record_discord_message_seen(make_message(message_id=303), status="processing")
    adapter._record_discord_response(
        reply_to="303", result=SendResult(success=True, message_id="1"), content="done", final=True)
    assert adapter._discord_recovery_cursor("123") is None


@pytest.mark.asyncio
async def test_configured_48h_window_replays_20h_old_input_once(adapter):
    class Window(FakeChannel):
        async def history(self, *, after, **kwargs):
            for msg in self._history_messages:
                if msg.created_at > after:
                    yield msg

    channel = Window()
    for hours in (20, 49):
        message = _mentioned(adapter, hours)
        message.channel = channel
        message.created_at -= dt.timedelta(hours=hours)
        channel._history_messages.append(message)
    adapter._client.get_channel = lambda _: channel
    adapter.config.extra["missed_message_backfill"] = {
        "enabled": True, "channels": ["123"], "window_seconds": 48 * 3600,
    }
    for _ in range(2):
        await adapter._ensure_missed_message_backfill_task()
    assert [call.args[0].id for call in adapter._handle_message.await_args_list] == [20]


@pytest.mark.asyncio
async def test_stored_cursor_cannot_widen_scan_window_or_leak_into_threads(adapter):
    """after = max(cursor, now - window): an old cursor must not resurrect messages outside the window,
    and a parent channel's cursor is never applied to its child threads."""
    class RecordingChannel(FakeChannel):
        def __init__(self, *args, threads=(), **kwargs):
            super().__init__(*args, **kwargs)
            self.threads = list(threads)
            self.seen_after = []

        def history(self, **kwargs):
            self.seen_after.append(kwargs["after"])
            return super().history(**kwargs)

    thread = RecordingChannel(channel_id=456, parent_id=123)
    channel = RecordingChannel(channel_id=123, threads=[thread])
    window_floor = datetime.now(dt.UTC) - dt.timedelta(hours=1)
    old_cursor = ((int((window_floor - dt.timedelta(hours=11)).timestamp() * 1000) - 1420070400000) << 22)
    fresh_cursor = ((int((window_floor + dt.timedelta(minutes=30)).timestamp() * 1000) - 1420070400000) << 22)

    adapter._advance_discord_recovery_cursor("123", str(old_cursor))
    async for _ in adapter._iter_channel_and_thread_messages(channel, limit=10, after=window_floor, seen_channels=set()):
        pass
    assert channel.seen_after == [window_floor]  # stale cursor ignored
    assert thread.seen_after == [window_floor]  # parent's cursor not inherited

    adapter._advance_discord_recovery_cursor("123", str(fresh_cursor))
    async for _ in adapter._iter_channel_and_thread_messages(channel, limit=10, after=window_floor, seen_channels=set()):
        pass
    assert not isinstance(channel.seen_after[-1], dt.datetime)  # newer cursor narrows (discord.Object)
    assert thread.seen_after[-1] == window_floor


def _merged_backfill_adapter(adapter, monkeypatch, messages):
    async def fake_candidates(_channels):
        for message in messages:
            yield message

    monkeypatch.setattr(adapter, "_iter_missed_message_backfill_candidates", fake_candidates)
    monkeypatch.setattr(adapter, "_missed_message_backfill_channels", lambda: {"123"})


def _mentioned(adapter, message_id):
    bot_user = adapter._client.user
    return make_message(message_id=message_id, content=f"<@{bot_user.id}> go", mentions=[bot_user])


@pytest.mark.asyncio
async def test_merged_turn_killed_mid_run_is_not_redispatched_out_of_order(adapter, monkeypatch):
    """A merged turn A+B+C dies mid-run: the head holds the claim, so every absorbed id must hold it
    too. Otherwise the reconnect scan skips A but dispatches B and C as new turns ahead of it."""
    a, b, c = (_mentioned(adapter, mid) for mid in (201, 202, 203))
    event = MessageEvent(text="a b c", message_type=MessageType.TEXT, raw_message=a, message_id="203",
                         absorbed_message_ids=["201", "202", "203"])
    adapter._record_discord_processing_start(event, emoji_ack=False)  # then the gateway dies

    _merged_backfill_adapter(adapter, monkeypatch, [a, b, c])
    await adapter._run_missed_message_backfill()
    assert adapter._handle_message.await_count == 0


@pytest.mark.asyncio
async def test_message_folded_into_running_turn_gets_the_turns_claim(adapter, monkeypatch):
    """A steer folded into a turn that already started is absorbed late: it needs the claim as well."""
    from gateway.receipt_drops import bind_adapter, join_event

    a, b = _mentioned(adapter, 211), _mentioned(adapter, 212)
    running = MessageEvent(text="a", message_type=MessageType.TEXT, raw_message=a, message_id="211")
    adapter._record_discord_processing_start(running, emoji_ack=False)
    joined = MessageEvent(text="b", message_type=MessageType.TEXT, raw_message=b, message_id="212")
    bind_adapter(joined, adapter)
    running.absorb_turn_input(joined)
    join_event(joined)
    await asyncio.gather(*adapter.__dict__.get("_joined_ledger_tasks", ()))

    _merged_backfill_adapter(adapter, monkeypatch, [a, b])
    await adapter._run_missed_message_backfill()
    assert adapter._handle_message.await_count == 0

    adapter._record_discord_processing_complete(running, ProcessingOutcome.SUCCESS)
    assert adapter._discord_message_is_persistently_complete("212") is True


@pytest.mark.asyncio
async def test_completion_before_a_delayed_steer_claim_leaves_the_steered_id_responded(adapter):
    """The turn completes before a steered message's detached claim worker runs: the late claim
    must not turn the answered id back into an in-flight one that expiry would re-dispatch."""
    from gateway.receipt_drops import bind_adapter, join_event

    a, b = _mentioned(adapter, 221), _mentioned(adapter, 222)
    running = MessageEvent(text="a", message_type=MessageType.TEXT, raw_message=a, message_id="221")
    adapter._record_discord_processing_start(running, emoji_ack=False)
    joined = MessageEvent(text="b", message_type=MessageType.TEXT, raw_message=b, message_id="222")
    bind_adapter(joined, adapter)
    running.absorb_turn_input(joined)

    adapter._record_discord_processing_complete(running, ProcessingOutcome.SUCCESS)  # B's worker has not run
    join_event(joined)
    await asyncio.gather(*adapter.__dict__.get("_joined_ledger_tasks", ()))

    assert adapter._discord_message_is_persistently_complete("222") is True
    assert adapter._discord_message_has_active_claim("222") is False


@pytest.mark.asyncio
async def test_restored_envelope_claims_its_own_head_id_too(adapter):
    """A restored envelope has no live message: its head id still needs the turn's claim, and its
    completion must reach every carried id."""
    from gateway.config import Platform
    from gateway.platforms.event import SessionSource

    source = SessionSource(platform=Platform.DISCORD, chat_id="123", chat_type="channel", user_id="42")
    event = MessageEvent(text="a b", message_type=MessageType.TEXT, source=source, message_id="302",
                         absorbed_message_ids=["301", "302"])
    assert event.raw_message is None
    adapter._record_discord_processing_start(event, emoji_ack=False)
    assert adapter._discord_message_has_active_claim("301") is True
    assert adapter._discord_message_has_active_claim("302") is True

    adapter._record_discord_processing_complete(event, ProcessingOutcome.SUCCESS)
    assert adapter._discord_message_is_persistently_complete("301") is True
    assert adapter._discord_message_is_persistently_complete("302") is True


@pytest.mark.asyncio
async def test_ids_owned_by_an_unresolved_durable_envelope_are_not_backfilled(adapter, tmp_path):
    """A merged A+B queued behind an unknown turn holds no ledger claim, yet it will run both ids:
    the scan must not admit B separately (A+B, then B again)."""
    from hermes_state import SessionDB
    from hermes_state_runtime import admit_session_input, begin_runtime_epoch

    db = SessionDB(db_path=tmp_path / "state.db")
    db.create_session("s", source="test")
    epoch = begin_runtime_epoch(db, instance_id="current")
    envelope = {"native_text_v1": {"event": {"message_id": "402", "absorbed_message_ids": ["401", "402"]}}}
    admit_session_input(db, epoch=epoch, principal_id="messaging:x", session_id="s", request_id="401", payload=envelope)
    adapter.gateway_runner = SimpleNamespace(session_authority=SimpleNamespace(db=db, profile_id=str(tmp_path)))

    assert await adapter._should_backfill_discord_message(_mentioned(adapter, 402)) is False
    assert await adapter._should_backfill_discord_message(_mentioned(adapter, 401)) is False
    assert await adapter._should_backfill_discord_message(_mentioned(adapter, 403)) is True


@pytest.mark.asyncio
async def test_capped_reconnect_reaches_later_channels_after_earlier_replies(adapter, monkeypatch):
    from gateway.platforms.base import SendResult

    channels = {i: FakeChannel(channel_id=i) for i in (1, 2, 3)}
    for i, channel in channels.items():
        channel._history_messages = [make_message(message_id=i, channel=channel)]
    adapter._client.get_channel = channels.get
    adapter.config.extra["missed_message_backfill"] = {"enabled": True, "channels": ["1", "2", "3"], "limit": 2}
    monkeypatch.setenv("DISCORD_REQUIRE_MENTION", "false")
    await adapter._ensure_missed_message_backfill_task()
    assert [call.args[0].id for call in adapter._handle_message.await_args_list] == [1, 2]
    for mid in ("1", "2"):
        adapter._record_discord_response(
            reply_to=mid, result=SendResult(success=True, message_id="10"), content="done", final=True)
        assert adapter._discord_recovery_cursor(mid) is None
    await adapter._ensure_missed_message_backfill_task()
    assert [call.args[0].id for call in adapter._handle_message.await_args_list] == [1, 2, 3]
    assert adapter._recovery_scan_status == "success"
