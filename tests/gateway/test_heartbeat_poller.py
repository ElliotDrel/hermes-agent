"""Heartbeat polls wake idle adapters, never accumulate deferred ticks."""

import asyncio
from types import SimpleNamespace

import pytest

from gateway.config import Platform, PlatformConfig
from gateway.platforms.base import BasePlatformAdapter, SendResult
from gateway.platforms.event import MessageEvent
from gateway.response_filters import INTERNAL_NOTIFICATION_DISPLAY_KIND, display_kind_for_event
from gateway.run import GatewayRunner
from gateway.session import SessionSource, build_session_key
from hermes_cli.heartbeat import HeartbeatManager


class _HeartbeatAdapter(BasePlatformAdapter):
    """Real adapter lifecycle with an in-memory wire transport, no bot/model."""

    async def connect(self, *, is_reconnect=False):
        return True

    async def disconnect(self):
        pass

    async def get_chat_info(self, chat_id):
        return {}

    async def send(self, chat_id, content, reply_to=None, metadata=None):
        return SendResult(success=True, message_id="wire-1")


@pytest.fixture
def poller(monkeypatch):
    from hermes_cli import goals, heartbeat

    goals._DB_CACHE.clear()
    goals._get_session_db()
    clock = SimpleNamespace(now=1000.0)
    monkeypatch.setattr(heartbeat, "time", SimpleNamespace(time=lambda: clock.now))
    source = SessionSource(platform=Platform.TELEGRAM, chat_id="42", user_id="42", chat_type="dm", message_id="watch-cmd")
    key = build_session_key(source)
    adapter = _HeartbeatAdapter(PlatformConfig(enabled=True, typing_indicator=False), Platform.TELEGRAM)
    runner = object.__new__(GatewayRunner)
    runner._running_agents = {}
    runner._delivery_adapter_for = lambda source: adapter
    runner._run_in_executor_with_context = asyncio.to_thread
    watch = {key: (source, "heartbeat-session")}
    HeartbeatManager("heartbeat-session").set("check status", 60)
    yield runner, adapter, watch, key, clock
    goals._DB_CACHE.clear()


@pytest.mark.asyncio
async def test_idle_wake_coalesces_intervals_while_adapter_owns_turn(poller):
    runner, adapter, watch, key, clock = poller
    started, release = asyncio.Event(), asyncio.Event()
    received = []

    async def handler(event):
        event._heartbeat_execution_started = True  # fake agent execution boundary
        received.append(event)
        started.set()
        await release.wait()

    adapter.set_message_handler(handler)
    # A remembered topic must not redirect the watched session or introduce an
    # executor yield between the idle check and the adapter's session claim.
    adapter._topic_recovery_fn = lambda source: "another-topic"
    try:
        clock.now += 60
        await runner._heartbeat_poll_once(watch)
        assert key in adapter._active_sessions, "idle poll must start a turn, not park it in FIFO"
        await asyncio.wait_for(started.wait(), 2)
        for _ in range(14):
            clock.now += 60
            await runner._heartbeat_poll_once(watch)
        assert len(received) == 1
        assert not received[0].internal  # authorization and emergency-stop still apply
        # Gateway-stamped provenance: the turn may end silently (#113031) and is not a reply to
        # the message that registered the watch (#112149).
        assert display_kind_for_event(received[0]) == INTERNAL_NOTIFICATION_DISPLAY_KIND
        assert received[0].source.message_id is None
        assert runner._queue_depth(key, adapter=adapter) == 0
        assert HeartbeatManager("heartbeat-session").state.fire_count == 1
    finally:
        release.set()
        await asyncio.gather(*adapter._background_tasks)


@pytest.mark.asyncio
async def test_unavailable_or_busy_session_leaves_persisted_tick_due(poller):
    runner, adapter, watch, key, clock = poller
    clock.now += 900
    original = HeartbeatManager("heartbeat-session").state.to_json()
    user = MessageEvent(text="user follow-up", source=watch[key][0])
    # Missing adapter and missing handler must not consume a due tick.
    runner._delivery_adapter_for = lambda source: None
    await runner._heartbeat_poll_once(watch)
    runner._delivery_adapter_for = lambda source: adapter
    await runner._heartbeat_poll_once(watch)

    async def handler(event):
        event._heartbeat_execution_started = True  # fake agent execution boundary

    adapter.set_message_handler(handler)
    for state in (runner._running_agents, adapter._active_sessions, adapter._pending_messages):
        state[key] = user
        await runner._heartbeat_poll_once(watch)
        assert state[key] is user
        state.pop(key)
    assert HeartbeatManager("heartbeat-session").state.to_json() == original
    await runner._heartbeat_poll_once(watch)
    assert key in adapter._active_sessions
    await asyncio.gather(*adapter._background_tasks)
    assert HeartbeatManager("heartbeat-session").state.fire_count == 1
    assert runner._queue_depth(key, adapter=adapter) == 0


@pytest.mark.asyncio
async def test_emergency_stop_holds_due_tick_without_messaging_until_resume(poller, monkeypatch):
    """`hermes pause` must not turn a due heartbeat into a chat message on every poll (prod: ~10k
    identical paused notices in 5h); the tick fires normally after `hermes resume`."""
    from agent import estop

    runner, adapter, watch, _key, clock = poller
    runner._is_user_authorized = lambda source: True
    sent, received = [], []

    async def send(chat_id, content, reply_to=None, metadata=None):
        sent.append(content)
        return SendResult(success=True, message_id="wire-1")

    async def real_gateway(event):
        received.append(event)
        return await runner._handle_message(event)

    monkeypatch.setattr(adapter, "send", send)
    adapter.set_message_handler(real_gateway)
    clock.now += 900
    original = HeartbeatManager("heartbeat-session").state.to_json()
    estop.engage(reason="maintenance")
    for _ in range(3):
        await runner._heartbeat_poll_once(watch)
        await asyncio.gather(*adapter._background_tasks)
    assert (received, sent) == ([], [])
    assert HeartbeatManager("heartbeat-session").state.to_json() == original

    async def agent_turn(event):
        event._heartbeat_execution_started = True  # fake agent execution boundary
        received.append(event)

    estop.disengage()
    adapter.set_message_handler(agent_turn)
    await runner._heartbeat_poll_once(watch)
    await asyncio.gather(*adapter._background_tasks)
    assert len(received) == 1
    assert HeartbeatManager("heartbeat-session").state.fire_count == 1


@pytest.mark.asyncio
async def test_emergency_stop_gate_drops_heartbeat_silently_but_tells_real_users(poller, monkeypatch):
    from agent import estop

    runner, adapter, watch, key, _clock = poller
    source = watch[key][0]
    runner._is_user_authorized = lambda source: True
    sent = []

    async def send(chat_id, content, reply_to=None, metadata=None):
        sent.append(content)
        return SendResult(success=True, message_id="wire-1")

    monkeypatch.setattr(adapter, "send", send)
    adapter.set_message_handler(runner._handle_message)
    estop.engage(reason="maintenance")
    heartbeat = runner._synthetic_prompt_event(source, "check status")
    heartbeat._heartbeat_session_id = "heartbeat-session"
    await adapter.handle_message(heartbeat)
    await asyncio.gather(*adapter._background_tasks)
    assert sent == []

    await adapter.handle_message(MessageEvent(text="are you there?", source=source))
    await asyncio.gather(*adapter._background_tasks)
    assert len(sent) == 1 and estop.paused_reply() in sent[0]


@pytest.mark.asyncio
@pytest.mark.parametrize(("script", "expected"), [
    ("print('build ready')", "build ready"),
    ("""print('data\\n{"wakeAgent": false}\\n')""", None),
    ("raise SystemExit(1)", "failed"),
    (None, "failed"),
    ("raise RuntimeError('private detail')", "failed"),
    ("import time; time.sleep(30)", "failed"),
])
async def test_gate_controls_gateway_admission(poller, monkeypatch, script, expected):
    from cron import scheduler
    from hermes_constants import get_hermes_home
    from tests.waiting import async_wait_until

    runner, adapter, watch, key, clock = poller
    source, sid = watch[key]
    path = get_hermes_home() / "scripts" / "ready.py"
    path.parent.mkdir(exist_ok=True)
    if script is not None:
        path.write_text(script, encoding="utf-8")
    monkeypatch.setattr(scheduler, "_SCRIPT_TIMEOUT", 2)
    received = []

    async def handler(event):
        event._heartbeat_execution_started = True
        received.append(event.text)

    async def manager(event):
        return HeartbeatManager(sid), None

    runner._resume_caller_is_admin = lambda source: True
    runner._get_heartbeat_manager_for_event = manager
    runner._session_key_for_source = lambda source: key
    runner._register_heartbeat_watch = lambda *args: None
    adapter.set_message_handler(handler)
    await runner._handle_heartbeat_command(MessageEvent(
        text="/heartbeat every 1m --gate ready.py report changes", source=source))
    clock.now += 60

    async def claimed():
        await runner._heartbeat_poll_once(watch)
        return HeartbeatManager(sid).state.fire_count

    await async_wait_until(claimed, timeout=30, what="gate decision")
    await asyncio.gather(*adapter._background_tasks)
    assert HeartbeatManager(sid).state.fire_count == 1
    if expected is None:
        assert received == []
    else:
        assert len(received) == 1
        assert "report changes" in received[0]
        assert "--gate" not in received[0]
        if expected == "build ready":
            assert received[0].endswith(expected)
        else:
            assert "gate failed" in received[0].lower()
            assert "private detail" not in received[0] and str(path) not in received[0]


@pytest.mark.asyncio
@pytest.mark.parametrize(("platform", "admin", "reply"), [
    (Platform.TELEGRAM, False, "explicitly configured gateway admin"),
    (Platform.LOCAL, True, "only in gateway chats"),
])
async def test_gate_is_refused_for_non_admins_and_local_chats(poller, platform, admin, reply):
    runner, _, watch, key, _ = poller
    source, sid = watch[key]
    source = SessionSource(platform=platform, chat_id="42", user_id="42", chat_type="dm")

    async def manager(event):
        return HeartbeatManager(sid), None

    runner._get_heartbeat_manager_for_event = manager
    runner._session_key_for_source = lambda source: key
    runner._register_heartbeat_watch = lambda *args: None
    runner._resume_caller_is_admin = lambda source: admin
    answer = await runner._handle_heartbeat_command(MessageEvent(
        text="/heartbeat every 1m --gate local.py run", source=source))
    assert reply in answer
    assert not HeartbeatManager(sid).state.gate and HeartbeatManager(sid).state.prompt == "check status"


@pytest.mark.asyncio
async def test_blocked_gate_does_not_delay_other_watch(poller, monkeypatch):
    import threading

    runner, adapter, watch, key, clock = poller
    other = SessionSource(platform=Platform.TELEGRAM, chat_id="43", user_id="43", chat_type="dm")
    watch[build_session_key(other)] = (other, "other")
    HeartbeatManager("other").set("fast", 60)
    HeartbeatManager(watch[key][1]).set_gated("slow", 60, "slow.py")
    release = threading.Event()
    fast = asyncio.Event()

    def block(script):
        release.wait(5)

    async def handler(event):
        event._heartbeat_execution_started = True
        fast.set()

    adapter.set_message_handler(handler)
    monkeypatch.setattr("hermes_cli.heartbeat._gate_context", block)
    clock.now += 60
    poll = asyncio.create_task(runner._heartbeat_poll_once(watch))
    try:
        await asyncio.wait_for(fast.wait(), 2)
        await asyncio.wait_for(asyncio.shield(poll), 2)
        assert HeartbeatManager(watch[key][1]).state.fire_count == 0
    finally:
        release.set()
        await poll
        await asyncio.gather(*adapter._background_tasks)
