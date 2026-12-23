"""Admitted heartbeat work belongs to a conversation, not a reusable route."""
import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from evals.heartbeat_idle_wire import WireAdapter
from gateway.config import GatewayConfig, Platform, PlatformConfig
from gateway.run import GatewayRunner
from gateway.session import SessionSource, SessionStore
from hermes_cli.heartbeat import HeartbeatState, migrate_heartbeat_to_session, save_heartbeat


@pytest.mark.asyncio
@pytest.mark.parametrize("boundary", ["reset", "suspend", "compression", "prepare-reset", "prepare-suspend", "unchanged"])
async def test_admitted_heartbeat_executes_only_in_own_conversation(tmp_path, boundary):
    runner = GatewayRunner.__new__(GatewayRunner)
    runner.config = GatewayConfig()
    runner._running_agents = {}
    runner._run_in_executor_with_context = asyncio.to_thread
    runner.session_store = SessionStore(tmp_path / "sessions", runner.config)
    adapter = WireAdapter(PlatformConfig(enabled=True, typing_indicator=False), Platform.TELEGRAM)
    adapter.wire = []
    runner._delivery_adapter_for = lambda source: adapter
    runner._is_telegram_topic_lane = lambda source: False
    runner._cache_session_source = lambda *args: None
    runner._clear_session_env = lambda tokens: None
    source = SessionSource(platform=Platform.TELEGRAM, chat_id="boundary", user_id="owner")
    entry = runner.session_store.get_or_create_session(source)
    key, old = entry.session_key, entry.session_id
    await runner._warm_goals_session_db("test")
    save_heartbeat(old, HeartbeatState(prompt="old work", interval_seconds=60, created_at=1))
    executions = []

    def change():
        if "reset" in boundary:
            runner.session_store.reset_session(key)
        elif "suspend" in boundary:
            runner.session_store.suspend_session(key)
        elif boundary == "compression":
            child = old + "-child"
            runner.session_store._db_for_key(key).publish_compression_child(
                parent_session_id=old, child_session_id=child, source="telegram",
                require_compression_lease=False, model="offline", model_config={},
                system_prompt="offline", messages=[{"role": "user", "content": "retained"}],
            )
            assert migrate_heartbeat_to_session(old, child)
            assert runner.session_store.advance_compression_session(key, old, child)

    async def prepare(*args):
        if boundary.startswith("prepare-"):
            change()
        return runner._PreparedTurn([], "", "old work", "old work", None, None), {}

    async def model(**kwargs):
        executions.append(kwargs["session_id"])
        raise asyncio.CancelledError  # stop before unrelated post-turn delivery

    runner._hmwa_prepare_turn = prepare
    runner._run_agent = model
    runner.hooks = SimpleNamespace(emit=AsyncMock())
    adapter.set_message_handler(lambda event: runner._handle_message_with_agent(event, source, key, 1))
    try:
        await runner._heartbeat_poll_once({key: (source, old)})
        assert key in adapter._session_tasks  # prove admission before changing ownership
        if not boundary.startswith("prepare-"):
            change()
        await asyncio.gather(*adapter._background_tasks, return_exceptions=True)
        await asyncio.sleep(0)
        expected = [old + "-child"] if boundary == "compression" else [old] if boundary == "unchanged" else []
        assert executions == expected
        if boundary == "suspend":
            assert runner.session_store.peek_session_id(key) != old  # normal reset policy still runs
    finally:
        runner.session_store.close_all_db_handles()


@pytest.mark.asyncio
async def test_restart_does_not_restore_suspended_heartbeat(tmp_path):
    from gateway.run_heartbeat_restore import restore_heartbeat_watches

    config = GatewayConfig()
    store = SessionStore(tmp_path / "sessions", config)
    source = SessionSource(platform=Platform.TELEGRAM, chat_id="stopped", user_id="owner")
    entry = store.get_or_create_session(source)
    save_heartbeat(entry.session_id, HeartbeatState(prompt="stale work", interval_seconds=60, created_at=1))
    store.suspend_session(entry.session_key)
    store.close_all_db_handles()
    runner = GatewayRunner.__new__(GatewayRunner)
    runner.config = config
    runner.session_store = SessionStore(tmp_path / "sessions", config)
    runner._heartbeat_watch = {}
    runner._start_heartbeat_poller = lambda: None
    runner._run_in_executor_with_context = asyncio.to_thread
    try:
        await restore_heartbeat_watches(runner)
        assert runner._heartbeat_watch == {}
        restored = runner.session_store.lookup_by_session_key(entry.session_key)
        assert restored.suspended and restored.session_id == entry.session_id
    finally:
        runner.session_store.close_all_db_handles()


@pytest.mark.asyncio
@pytest.mark.usefixtures("authority_cwd_in_tmp")
@pytest.mark.parametrize("change", ["pause", "clear", "replace", "pause-during-write", "unchanged"])
async def test_queued_tick_is_dropped_once_its_heartbeat_changed(monkeypatch, change):
    """A due tick waits in the durable FIFO behind a running reply. ``/heartbeat pause``, ``clear`` or
    a new ``/heartbeat`` in that time wins: the old instruction never runs."""
    import threading

    from gateway import session_automation
    from gateway.platforms.base import SendResult
    from gateway.platforms.event import MessageEvent
    from gateway.session_authority import initialize_session_authority
    from hermes_cli.heartbeat import HeartbeatManager
    from hermes_state_runtime import list_session_admissions
    from plugins.platforms.discord.adapter import DiscordAdapter
    from tests.waiting import async_wait_until

    monkeypatch.setenv("DISCORD_ALLOWED_USERS", "42")
    runner = GatewayRunner(GatewayConfig())
    adapter = DiscordAdapter(PlatformConfig(enabled=True, token="fixture-token", typing_indicator=False))
    monkeypatch.setattr(adapter, "send", AsyncMock(return_value=SendResult(success=True, message_id="sent")))
    adapter.gateway_runner = runner
    runner.adapters = {Platform.DISCORD: adapter}
    authority = await initialize_session_authority(runner, profile_id="default", instance_id="owner")
    runner._wire_adapter_handlers(adapter)
    executed, reply_done, write_may_run = [], asyncio.Event(), threading.Event()

    async def model(**kwargs):
        executed.append(kwargs["message"])
        if len(executed) == 1:
            await reply_done.wait()
        return {"final_response": "reply", "messages": [], "api_calls": 1}

    monkeypatch.setattr(runner, "_run_agent", model)
    source = adapter.build_source(chat_id="42", chat_type="dm", user_id="42")
    await adapter.handle_message(MessageEvent(text="hello", source=source, message_id="A"))
    await async_wait_until(lambda: executed, timeout=20, what="the running reply")
    key = runner._session_key_for_source(source)
    entry = runner.session_store.lookup_by_session_key(key)
    sid = entry.session_id
    save_heartbeat(sid, HeartbeatState(prompt="old work", interval_seconds=60, created_at=1))

    if change == "pause-during-write":
        insert = session_automation.admit_session_input

        def held(*args, **kwargs):
            assert write_may_run.wait(10)
            return insert(*args, **kwargs)
        monkeypatch.setattr(session_automation, "admit_session_input", held)
    poll = asyncio.create_task(runner._heartbeat_poll_once({key: (entry.origin, sid)}))
    if change == "pause-during-write":
        await async_wait_until(lambda: HeartbeatManager(sid).state.fire_count, timeout=10, what="the claim")
    else:
        await poll
    if change.startswith("pause"):
        HeartbeatManager(sid).pause()
    elif change == "clear":
        HeartbeatManager(sid).clear()
    elif change == "replace":
        HeartbeatManager(sid).set("new work", 3600)
    write_may_run.set()
    await poll
    owner = authority.logical_owner(sid)
    assert len(list_session_admissions(authority.db, session_id=owner)) == 2  # the reply and the tick behind it

    reply_done.set()
    await async_wait_until(lambda: not list_session_admissions(authority.db, session_id=owner), timeout=20,
                           what="both turns to settle")
    ticks = [text for text in executed if "old work" in str(text)]
    assert len(ticks) == (1 if change == "unchanged" else 0)
