"""A user-created Discord thread is titled only under ``discord.auto_title_manual_threads``, and a human rename wins.

The real adapter, gateway runner methods, config loader and session store run against a temporary
Hermes home; only Discord's transport (the client's channel cache, ``fetch_channel`` and the thread's
``edit``) is faked.
"""
from __future__ import annotations

import types
from datetime import UTC, datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

import gateway.run as gateway_run
import plugins.platforms.discord.adapter as discord_platform
from gateway.config import GatewayConfig, Platform, load_gateway_config
from gateway.run_turn_runner import TurnRunner
from gateway.session import SessionStore
from plugins.platforms.discord.adapter import DiscordAdapter

HUMAN_NAME, TITLE = "debugging the cron job", "Cron job debugging"


class _Thread:
    """discord.py's cached thread: ``edit`` answers with the applied thread, as the SDK does."""

    def __init__(self) -> None:
        self.id, self.name, self.parent_id, self.archived = 800, HUMAN_NAME, 700, False
        self.parent = SimpleNamespace(id=700, name="ops", topic=None, guild=SimpleNamespace(id=1, name="Hermes Server"))
        self.guild = self.parent.guild
        self.edit = AsyncMock(side_effect=self._apply)

    async def _apply(self, *, name: str, reason: str | None = None) -> _Thread:
        self.name = name
        return self


class Chat:
    """One Discord thread served by a real adapter + runner, configured through ``config.yaml``."""

    def __init__(self, home, monkeypatch: pytest.MonkeyPatch, config_yaml: str) -> None:
        home.mkdir(exist_ok=True)
        (home / "config.yaml").write_text(config_yaml, encoding="utf-8")
        monkeypatch.setenv("HERMES_HOME", str(home))
        monkeypatch.setattr(discord_platform.discord, "Thread", _Thread, raising=False)
        monkeypatch.setattr(discord_platform, "DISCORD_AVAILABLE", True)
        monkeypatch.setenv("DISCORD_BOT_TOKEN", "fake")
        monkeypatch.setenv("DISCORD_REQUIRE_MENTION", "false")
        self.thread = _Thread()
        self.fetch = AsyncMock(return_value=self.thread)
        self.adapter = DiscordAdapter(load_gateway_config().platforms[Platform.DISCORD])
        self.adapter._client = SimpleNamespace(
            user=SimpleNamespace(id=999), get_channel=lambda _id: self.thread, fetch_channel=self.fetch,
        )
        self.adapter._text_batch_delay_seconds = 0
        self.adapter._discord_history_backfill = lambda: False
        self.adapter.handle_message = AsyncMock()
        self.store = SessionStore(home / "sessions", GatewayConfig())
        self.runner = object.__new__(gateway_run.GatewayRunner)
        self.runner.session_store = self.store
        self.runner.adapters = {Platform.DISCORD: self.adapter}
        self.runner._delivery_adapter_for = lambda _source: self.adapter

    async def message(self, message_id: int):
        """Deliver one user message in the thread; return the source the runner receives."""
        await self.adapter._handle_message(SimpleNamespace(
            id=message_id, content="why does it fail?", mentions=[], attachments=[], reference=None,
            created_at=datetime.now(UTC), channel=self.thread,
            author=SimpleNamespace(id=42, display_name="Alice", name="alice")))
        return self.adapter.handle_message.await_args.args[0].source

    async def title(self, source) -> None:
        await self.runner._rename_discord_auto_thread_for_session_title(source, "sess-1", TITLE)

    def close(self) -> None:
        self.store.close_all_db_handles()


OPT_IN = "discord:\n  auto_title_manual_threads: true\n"


@pytest.fixture
def chat(tmp_path, monkeypatch):
    made: list[Chat] = []

    def make(config_yaml: str = OPT_IN) -> Chat:
        made.append(Chat(tmp_path / f"home-{len(made)}", monkeypatch, config_yaml))
        return made[-1]

    yield make
    for c in made:
        c.close()


@pytest.mark.asyncio
async def test_a_manual_thread_is_named_only_after_the_operator_opts_in(chat):
    off = chat("discord:\n  require_mention: false\n")
    source = await off.message(1)
    assert source.auto_thread_initial_name is None
    assert not off.runner._is_discord_thread_lane(source)

    on = chat()
    source = await on.message(1)
    assert (source.auto_thread_created, source.auto_thread_initial_name) == (False, HUMAN_NAME)
    assert on.runner._is_discord_thread_lane(source)
    on.fetch.assert_not_awaited()  # the name comes from the event's own channel object


@pytest.mark.asyncio
async def test_the_opt_in_is_read_from_the_nested_platform_extra_too(chat):
    nested = chat("platforms:\n  discord:\n    extra:\n      auto_title_manual_threads: true\n")
    assert nested.runner._is_discord_thread_lane(await nested.message(1))


@pytest.mark.asyncio
async def test_a_relay_delivered_thread_keeps_its_existing_policy(chat):
    c = chat()
    source = await c.message(1)
    source.delivered_via_upstream_relay = True
    assert not c.runner._is_discord_thread_lane(source)


@pytest.mark.asyncio
async def test_the_title_lands_through_the_cached_thread_and_the_edit_reply(chat):
    c = chat()
    await c.title(await c.message(1))
    c.thread.edit.assert_awaited_once_with(name=TITLE, reason="Hermes semantic session title")
    assert c.thread.name == TITLE
    c.fetch.assert_not_awaited()


@pytest.mark.asyncio
async def test_a_human_rename_while_the_title_generates_wins(chat):
    c = chat()
    source = await c.message(1)
    c.thread.name = "Renamed by a human"  # gateway event updated the cached thread
    await c.title(source)
    c.thread.edit.assert_not_awaited()
    assert c.thread.name == "Renamed by a human"
    c.fetch.assert_not_awaited()


@pytest.mark.asyncio
async def test_a_cache_miss_fetches_the_thread_once(chat):
    c = chat()
    source = await c.message(1)
    c.adapter._client.get_channel = lambda _id: None
    await c.title(source)
    c.fetch.assert_awaited_once_with(800)
    assert c.thread.name == TITLE


@pytest.mark.asyncio
async def test_an_edit_reply_that_is_not_the_title_is_not_applied(chat):
    c = chat()
    source = await c.message(1)
    c.thread.edit = AsyncMock(return_value=SimpleNamespace(name="something else"))
    assert not await c.adapter.rename_thread("800", TITLE, only_if_current_name=source.auto_thread_initial_name)
    assert c.adapter._semantic_thread_renames._records == {}


@pytest.mark.asyncio
async def test_a_title_retry_keeps_the_opening_name_after_a_human_rename(chat):
    c = chat()
    opening = await c.message(1)
    key = c.store.get_or_create_session(opening).session_key
    c.thread.name = "Renamed by a human"
    follow_up = await c.message(2)  # the next event stamps the human's name as ITS snapshot
    assert follow_up.auto_thread_initial_name == "Renamed by a human"

    recovered = c.runner._recover_discord_auto_thread_source(follow_up, key)
    assert (recovered.auto_thread_created, recovered.auto_thread_initial_name) == (False, HUMAN_NAME)
    await c.title(recovered)
    c.thread.edit.assert_not_awaited()
    assert c.thread.name == "Renamed by a human"


@pytest.mark.asyncio
async def test_the_title_callback_registers_only_for_an_opted_in_manual_thread(chat):
    for yaml_text, registered in ((OPT_IN, True), ("discord:\n  require_mention: false\n", False)):
        c = chat(yaml_text)
        source = await c.message(1)
        key = c.store.get_or_create_session(source).session_key
        scheduled: list = []
        c.runner._schedule_discord_semantic_thread_rename = lambda src, sid, title: scheduled.append(title)
        c.runner._is_telegram_topic_lane = lambda src: False
        c.runner._is_relay_discord_channel_lane = lambda src: False
        agent = types.SimpleNamespace(session_id="sess-1")
        holder = types.SimpleNamespace(_runner=c.runner)
        TurnRunner._attach_session_title_callback(holder, agent, types.SimpleNamespace(source=source, session_key=key))
        assert hasattr(agent, "_on_session_title") is registered
        if registered:
            agent._on_session_title(TITLE, "llm")
            assert scheduled == [TITLE]
