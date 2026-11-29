"""Missed-message recovery counts a dispatch only when the gateway accepted it.

Real ``GatewayRunner`` + ``DiscordAdapter`` ingress + base ``handle_message`` + ``SessionAuthority``
over SQLite; only the agent turn and the Discord transport are stand-ins. A recovered message that
lands on a busy session while the runner drains is refused by the authority: it must not be
reported as dispatched, or it spends the scan's ``max_dispatches`` budget.
"""

import asyncio
import datetime as dt
from types import SimpleNamespace

import pytest
import pytest_asyncio

from tests.waiting import async_wait_until

CHANNEL_ID = 123


def _message(discord, channel, message_id, content):
    return SimpleNamespace(
        id=message_id, content=content, reactions=[], channel=channel, guild=channel.guild,
        author=SimpleNamespace(id=42, bot=False, display_name="u", name="u"),
        created_at=dt.datetime.now(dt.UTC), attachments=[], mentions=[], reference=None,
        type=discord.MessageType.default, message_snapshots=[], stickers=[], embeds=[],
        flags=SimpleNamespace(value=0), webhook_id=None,
    )


@pytest_asyncio.fixture
async def rig(monkeypatch, tmp_path):
    """A busy session ("holder" turn running) on a real runner and authority."""
    import discord
    from gateway.config import GatewayConfig, Platform, PlatformConfig
    from gateway.platforms.base import SendResult
    from gateway.run import GatewayRunner
    from gateway.session_authority import initialize_session_authority
    from gateway.session_results import execution_result
    from plugins.platforms.discord.adapter import DiscordAdapter

    for name, value in {"DISCORD_ALLOWED_USERS": "42", "DISCORD_ALLOW_ALL_USERS": "true", "DISCORD_REQUIRE_MENTION": "false",
                        "DISCORD_AUTO_THREAD": "false", "DISCORD_MISSED_MESSAGE_BACKFILL": "true",
                        "DISCORD_MISSED_MESSAGE_BACKFILL_MAX_DISPATCHES": "1"}.items():
        monkeypatch.setenv(name, value)
    runner = GatewayRunner(GatewayConfig(group_sessions_per_user=False))
    adapter = DiscordAdapter(PlatformConfig(enabled=True, token="fixture-token", typing_indicator=False,
                                            extra={"group_sessions_per_user": False}))
    channel = SimpleNamespace(id=CHANNEL_ID, parent_id=None, name="recovery", topic=None,
                              guild=SimpleNamespace(id=777, name="g"))
    adapter._client = SimpleNamespace(user=SimpleNamespace(id=999, bot=True, display_name="Hermes", name="hermes"),
                                      get_channel=lambda _id: channel, guilds=[])
    adapter._ready_event.set()
    adapter._text_batch_delay_seconds = 0.0
    adapter._busy_text_debounce_seconds = 0.0

    async def send(chat_id, content, reply_to=None, metadata=None):
        return SendResult(success=True, message_id="bot")
    monkeypatch.setattr(adapter, "send", send)
    adapter.gateway_runner = runner
    runner.adapters = {Platform.DISCORD: adapter}
    await initialize_session_authority(runner, profile_id="default", instance_id="owner")
    runner._wire_adapter_handlers(adapter, busy_text_mode="queue")

    executed, holder_running, release_holder = [], asyncio.Event(), asyncio.Event()

    async def turn(event, source, quick_key, run_generation):
        executed.append(event.text)
        if event.text == "holder":
            holder_running.set()
            await release_holder.wait()
        execution_result.get()["result"] = {"final_response": "ok", "messages": []}
        return "ok"
    monkeypatch.setattr(runner, "_handle_message_with_agent", turn)

    holder = _message(discord, channel, 1, "holder")
    admitted, role_authorized = adapter._discord_message_admission(holder, claim=True)
    assert admitted
    await adapter._handle_message(holder, role_authorized=role_authorized)
    await asyncio.wait_for(holder_running.wait(), 10)

    async def finish_holder():
        runner._draining = False
        release_holder.set()
        await async_wait_until(lambda: not adapter._active_sessions, what="session drained")
    yield SimpleNamespace(discord=discord, runner=runner, adapter=adapter, channel=channel, executed=executed,
                          finish_holder=finish_holder)
    await finish_holder()
    await asyncio.to_thread(runner.session_store.close_all_db_handles)


@pytest.mark.asyncio
@pytest.mark.parametrize("draining", [True, False], ids=["refused", "accepted"])
async def test_recovered_dispatch_into_a_busy_session_reports_the_gateway_verdict(rig, draining):
    rig.runner._draining = draining
    message = _message(rig.discord, rig.channel, 2, "recovered")

    reported = await rig.adapter._dispatch_recovered_message(message)

    await rig.finish_holder()

    assert reported is (not draining)
    if not draining:  # accepted: queued behind the holder, so it runs a beat after the holder finishes
        await async_wait_until(lambda: "recovered" in rig.executed, what="the accepted recovery ran")
    assert ("recovered" in rig.executed) is (not draining)  # refused: never ran


@pytest.mark.asyncio
async def test_scan_budget_is_not_spent_on_refused_recovered_dispatches(rig, monkeypatch):
    rig.runner._draining = True
    candidates = [_message(rig.discord, rig.channel, mid, f"recovered {mid}") for mid in (11, 12)]
    attempted = []
    dispatch = rig.adapter._dispatch_recovered_message

    async def spy(message):
        attempted.append(message.id)
        return await dispatch(message)

    async def iterate(_channels):
        for message in candidates:
            yield message
    monkeypatch.setattr(rig.adapter, "_dispatch_recovered_message", spy)
    monkeypatch.setattr(rig.adapter, "_iter_missed_message_backfill_candidates", iterate)
    monkeypatch.setattr(rig.adapter, "_missed_message_backfill_channels", lambda: {str(CHANNEL_ID)})

    await rig.adapter._run_missed_message_backfill()  # max_dispatches=1, both candidates refused

    assert attempted == [11, 12]
