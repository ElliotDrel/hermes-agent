"""Observable Working lifecycle across the network and native replay boundaries."""
import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from gateway.config import Platform, PlatformConfig
from gateway.platforms.event import Batch, DeliveryVerdict, MessageEvent, Receipt
from gateway.session import SessionSource
from gateway.session_envelope import restore_native
from plugins.platforms.discord.adapter import DiscordAdapter
from plugins.platforms.discord.progress_render import Activity, render
from plugins.platforms.discord.receipt_progress import Displays, preview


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
    turn.start(1)
    turn.awaiting_delivery()
    turn.finish(verdict)
    release.set()
    await asyncio.wait_for(asyncio.gather(*adapter._background_tasks), 3)
    if verdict == DeliveryVerdict.DELIVERED:
        adapter.delete_message.assert_awaited_once_with("11", "45")
    else:
        adapter.delete_message.assert_not_awaited()
