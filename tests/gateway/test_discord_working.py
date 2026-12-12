"""Observable Working lifecycle across the network and native replay boundaries."""
import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from gateway.config import Platform, PlatformConfig
from gateway.platforms.base import merge_pending_message_event
from gateway.platforms.event import Batch, DeliveryVerdict, MessageEvent, MessageType, Receipt
from gateway.session import SessionSource
from gateway.session_envelope import restore_native
from plugins.platforms.discord.adapter import DiscordAdapter
from plugins.platforms.discord.progress_render import Activity, render
from plugins.platforms.discord.receipt_progress import Displays, Working, preview


def test_queue_overflow_links_and_activity_fit():
    batches = tuple(Batch("r", (Receipt(str(n), "22", "milk [x]"),), number=n) for n in range(8, 13))
    text = render(batches[0], batches[1:], "44", "3m", [Activity("tool", "a" * 1300), Activity("message", "b" * 1200)])
    assert len(text) <= 2000
    assert text.startswith('↪ **["milk \\[x\\]"](https://discord.com/channels/44/22/8)**')
    assert "Queue - **4**" in text and "+1 more" in text
    assert "9️⃣" in text and "🔟" in text and "⏳ " in text.splitlines()[1]
    assert "1 tools, 0 messages hidden" in text and text.endswith("b" * 1200)


def test_replay_restores_first_id_and_all_members():
    envelope: dict = dict(source=SessionSource(platform=Platform.DISCORD, chat_id="2", chat_type="group").to_dict(),
                    timestamp="2026-01-01T00:00:00+00:00", event={"message_id": "3"})
    envelope["source"]["is_bot"] = False
    payload = {"text": "soup", "native_text_v1": envelope}
    assert restore_native(payload).message_ids == ("3",)
    envelope["event"]["member_ids"] = ["3", "4"]
    assert restore_native(payload).message_ids == ("3", "4")
    envelope["event"]["member_ids"] = ["3", "3"]
    with pytest.raises(ValueError, match="member"):
        restore_native(payload)


@pytest.mark.asyncio
@pytest.mark.parametrize("verdict", list(DeliveryVerdict))
async def test_late_working_post_requires_confirmed_delivery(verdict):
    adapter = DiscordAdapter(PlatformConfig(enabled=True, token="fake"))
    source = SessionSource(platform=Platform.DISCORD, chat_id="11", chat_type="group")
    event = MessageEvent(text="🍓", message_id="23", source=source)
    posted, release = asyncio.Event(), asyncio.Event()

    async def post(*args, **kwargs):
        posted.set()
        await release.wait()
        return SimpleNamespace(success=True, message_id="45")

    adapter.send, adapter.delete_message = post, AsyncMock(return_value=True)
    turn = Displays(adapter).open("test", event, preview(event, ()), "idle")
    await asyncio.wait_for(posted.wait(), 2)
    turn.start()
    turn.awaiting_delivery()
    turn.finish(verdict)
    release.set()
    await asyncio.wait_for(asyncio.gather(*adapter._background_tasks), 3)
    if verdict == DeliveryVerdict.DELIVERED:
        adapter.delete_message.assert_awaited_once_with("11", "45")
    else:
        adapter.delete_message.assert_not_awaited()


def test_skipped_documents_keep_both_notices_and_member_ids():
    head = MessageEvent(text="Skipped breakfast.pdf", message_type=MessageType.DOCUMENT, message_id="41")
    head.presentation = Working(MagicMock(), Batch("r", (Receipt("41", "2", head.text),)))
    second = MessageEvent(text="Skipped dinner.pdf", message_type=MessageType.DOCUMENT, message_id="42")
    pending = {"r": head}
    merge_pending_message_event(pending, "r", second, merge_text=True)
    assert pending["r"].message_ids == ("41", "42")
    assert pending["r"].text.splitlines() == ["Skipped breakfast.pdf", "Skipped dinner.pdf"]


@pytest.mark.asyncio
async def test_new_input_restarts_failed_publisher():
    adapter = DiscordAdapter(PlatformConfig(enabled=True, token="fake"))
    adapter.send = AsyncMock(side_effect=[SimpleNamespace(success=False), SimpleNamespace(success=True, message_id="31")])
    adapter.delete_message = AsyncMock(return_value=True)
    adapter._reactions_enabled = lambda: False
    source = SessionSource(platform=Platform.DISCORD, chat_id="11", chat_type="group")
    event = MessageEvent(text="apple", message_id="23", source=source)
    first = adapter._working.open("r", event, preview(event, ()), "idle")
    await first.card.publisher
    second = adapter._working.open("r", event, Receipt("24", "11", "rice"), "busy")
    await asyncio.wait_for(second.card.published.wait(), 2)
    assert adapter.send.await_count == 2
    first.finish(DeliveryVerdict.DELIVERED)
    second.finish(DeliveryVerdict.DELIVERED)
    await asyncio.wait_for(second.card.publisher, 3)
    adapter.delete_message.assert_awaited_once_with("11", "31")


@pytest.mark.asyncio
async def test_attachment_cannot_confirm_failed_final_text():
    from gateway.session_ingress import deliver_response

    adapter = DiscordAdapter(PlatformConfig(enabled=True, token="fake"))
    event = MessageEvent(text="apple", message_id="42",
                         source=SessionSource(platform=Platform.DISCORD, chat_id="11", chat_type="group"))
    event.presentation = Working(MagicMock(), Batch("r", (preview(event, ()),)))
    adapter.send_final_ledgered = AsyncMock(return_value=(SimpleNamespace(success=False), adapter))

    async def attachment(*args, record_delivery, **kwargs):
        record_delivery(SimpleNamespace(success=True))

    adapter._deliver_attachments = attachment
    await deliver_response(adapter, event, "r", "Your receipt")
    assert event.presentation.verdict == DeliveryVerdict.FAILED


@pytest.mark.asyncio
async def test_arrival_before_timer_callback_joins_still_open_batch(monkeypatch):
    from gateway import session_ingress_burst

    adapter = DiscordAdapter(PlatformConfig(enabled=True, token="fake"))
    adapter._message_handler = AsyncMock()
    adapter.gateway_runner = SimpleNamespace(_is_session_running=lambda _: True, _route_stop_epoch=lambda _: 0)
    adapter._busy_text_mode = "queue"
    adapter._busy_text_debounce_seconds = 0.35
    adapter._busy_text_hard_cap_seconds = 1
    adapter.send = AsyncMock(return_value=SimpleNamespace(success=False))
    adapter._reactions_enabled = lambda: False
    source = SessionSource(platform=Platform.DISCORD, chat_id="11", chat_type="group", user_id="42")
    first = MessageEvent(text="apple", message_id="41", source=source)
    second = MessageEvent(text="rice", message_id="42", source=source)
    now = 0.0
    clock = SimpleNamespace(monotonic=lambda: now)
    monkeypatch.setattr(session_ingress_burst, "time", clock)
    # A busy event loop can deliver the next callback before the due debounce timer runs.
    for now, event in ((0.0, first), (0.367, second)):
        ready = adapter.reserve_input(event, preview(event, ()), adapter._working.open, 0)
        ready.set_result(event)
    assert first.presentation is not None and first.presentation is second.presentation
    adapter._discard_text_debounce(adapter._event_session_key(first))
    await asyncio.gather(*adapter._background_tasks, return_exceptions=True)
