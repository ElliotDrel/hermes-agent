"""Presentation-only Discord progress through the real turn/configuration consumers."""
import asyncio
import copy
import importlib
import queue
import time
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
import hermes_yaml as yaml

from gateway.config import Platform
from gateway.display_config import resolve_display_setting
from gateway.platforms.base import SendResult
from gateway.progress_compositor import ProgressCompositor
from gateway.run_turn_bubble_cleanup import detach_turn_bubble_delete, register_bubble_cleanup, settle_detached_deletes
from gateway.run_turn_hygiene import settle_hold_expiry_flushes
from gateway.run_turn_runner import TurnRunner
from gateway.session import SessionSource
from gateway.turn_context import TurnContext
from tests.gateway.test_run_cleanup_progress import CleanupCaptureAdapter, _install_fakes, _make_runner


class LifecycleAdapter(CleanupCaptureAdapter):
    MAX_MESSAGE_LENGTH = 2000
    supports_code_blocks = True

    def __init__(self, platform=Platform.DISCORD):
        super().__init__(platform)
        self.operations = []

    async def send(self, chat_id, content, reply_to=None, metadata=None):
        result = await super().send(chat_id, content, reply_to, metadata)
        self.operations.append(("send", result.message_id, content))
        return result

    async def edit_message(self, chat_id, message_id, content, **kwargs):
        self.operations.append(("edit", message_id, content))
        return await super().edit_message(chat_id, message_id, content)

    async def delete_message(self, chat_id, message_id):
        self.operations.append(("delete", str(message_id), ""))
        return await super().delete_message(chat_id, message_id)


class LifecycleAgent:
    final_text = "[SILENT]"
    captured = []

    def __init__(self, **kwargs):
        self.tools = []
        self.tool_progress_callback = None
        self.status_callback = None
        self.interim_assistant_callback = None
        self.context_compressor = SimpleNamespace(last_prompt_tokens=32000, last_real_prompt_tokens=32000, last_total_tokens=33000, threshold_tokens=64000, context_length=128000)

    def get_activity_summary(self):
        return {"api_call_count": 5, "current_tool": "read_file"}

    def run_conversation(self, message, conversation_history=None, task_id=None, **kwargs):
        self.captured.append((message, copy.deepcopy(conversation_history)))
        command = "python -m pytest tests/gateway/test_composed_progress_lifecycle.py --verbose"
        self.tool_progress_callback("tool.started", "terminal", command, {"command": command})
        self.tool_progress_callback("tool.started", "terminal", command, {"command": command})
        from agent.conversation_compression import COMPACTION_STATUS, COMPACTION_DONE_STATUS
        self.status_callback("info", COMPACTION_STATUS)
        self.status_callback("compacted", COMPACTION_DONE_STATUS)
        if self.interim_assistant_callback:
            self.interim_assistant_callback("Checking the final result.")
        time.sleep(0.2)
        return {"final_response": self.final_text, "messages": [], "api_calls": 5}


def install_configured_runner(monkeypatch, tmp_path, config, agent_cls=LifecycleAgent):
    gateway_run = importlib.import_module("gateway.run")
    real_loader = gateway_run._load_gateway_config
    _install_fakes(monkeypatch, agent_cls, cleanup_on=False, cleanup_platform=Platform.DISCORD)
    monkeypatch.setattr(gateway_run, "_load_gateway_config", real_loader)
    monkeypatch.setattr(gateway_run, "_hermes_home", tmp_path)
    (tmp_path / "config.yaml").write_text(yaml.safe_dump(config), encoding="utf-8")
    adapter = LifecycleAdapter()
    runner = _make_runner(adapter)
    return runner, adapter


def composed_config(**overrides):
    return {"display": {"platforms": {"discord": {
        "progress_compositor": "single_message", "tool_progress": "all", **overrides,
    }}}}


async def start_compositor(turn):
    """Start the owned message and wait for its concurrent initial send, as the turn's lifetime does."""
    compositor = turn.start_progress_compositor()
    await compositor._start_task
    return compositor


def make_context(runner, adapter, **kwargs):
    source = SessionSource(platform=Platform.DISCORD, chat_id="thread", thread_id="thread")
    ctx = TurnContext(source=source, session_key="key", run_generation=1,
                      progress_compositor_mode="single_message", progress_queue=queue.Queue(),
                      resolve_display_setting=resolve_display_setting, user_config={},
                      _run_still_current=lambda: True, _status_chat_id="thread", **kwargs)
    ctx._status_adapter = adapter  # a property on v0.23.2, so not a constructor field
    return ctx, TurnRunner(runner, ctx)


@pytest.mark.asyncio
@pytest.mark.parametrize("final", ["[SILENT]", "A material heartbeat update."])
async def test_heartbeat_normal_progress_is_deleted_on_completion(monkeypatch, tmp_path, final):
    class Agent(LifecycleAgent):
        final_text = final
    runner, adapter = install_configured_runner(monkeypatch, tmp_path, composed_config(heartbeat_progress=True), Agent)
    history = [{"role": "user", "content": "original"}, {"role": "assistant", "content": "answer"}]
    original = copy.deepcopy(history)
    result = await runner._run_agent(message="heartbeat", context_prompt="", history=history,
                                    source=SessionSource(platform=Platform.DISCORD, chat_id="thread", thread_id="thread"),
                                    session_id="session", session_key="key", scheduled_heartbeat=True,
                                    persist_user_display_kind="internal_notification")
    await settle_detached_deletes()
    assert result["final_response"] == final
    assert history == original
    assert len(adapter.sent) == 1
    progress_id = adapter.sent[0]["message_id"]
    assert adapter.deleted == [{"chat_id": "thread", "message_id": progress_id}]
    assert adapter.operations[-1][0] == "delete"
    assert adapter.sent[0]["metadata"]["non_conversational"] is True
    rendered = "\n".join(edit["content"] for edit in adapter.edits)
    assert "`terminal`:" in rendered and "--verbose" in rendered
    assert "Compacting context" in rendered and "compaction complete" in rendered
    # Interim assistant text stays off for a heartbeat: that wiring is agent-facing, not display-only.
    assert "Checking the final result." not in rendered


@pytest.mark.asyncio
async def test_heartbeat_progress_delete_never_delays_the_turn_return(monkeypatch, tmp_path):
    """The delete is detached: the turn (and so the session guard and result delivery) returns while
    a slow Discord delete is still in flight, and the delete still removes only this turn's message."""
    runner, adapter = install_configured_runner(monkeypatch, tmp_path, composed_config(heartbeat_progress=True))
    release, attempted = asyncio.Event(), asyncio.Event()
    async def slow_delete(chat_id, message_id):
        attempted.set()
        await release.wait()
        adapter.deleted.append({"chat_id": chat_id, "message_id": message_id})
        return True
    adapter.delete_message = slow_delete
    try:
        result = await asyncio.wait_for(runner._run_agent(
            message="heartbeat", context_prompt="", history=[],
            source=SessionSource(platform=Platform.DISCORD, chat_id="thread", thread_id="thread"),
            session_id="session", session_key="key", scheduled_heartbeat=True,
            persist_user_display_kind="internal_notification"), 2.0)
        assert result["final_response"]
        assert adapter.deleted == []  # the 'slow' delete has not finished, yet the turn returned
    finally:
        release.set()
        await settle_detached_deletes()
    assert attempted.is_set()
    assert adapter.deleted == [{"chat_id": "thread", "message_id": adapter.sent[0]["message_id"]}]


@pytest.mark.asyncio
@pytest.mark.parametrize("value", [None, False, "off", "false", "0"])
async def test_config_loader_to_heartbeat_consumer_can_hide_progress(monkeypatch, tmp_path, value):
    from hermes_cli.plugins import discover_plugins
    discover_plugins()
    runner, adapter = install_configured_runner(monkeypatch, tmp_path, composed_config(heartbeat_progress=value))
    result = await runner._run_agent(message="heartbeat", context_prompt="", history=[],
                                    source=SessionSource(platform=Platform.DISCORD, chat_id="thread"),
                                    session_id="session", session_key="key", scheduled_heartbeat=True)
    assert result["final_response"] == "[SILENT]"
    assert adapter.sent == adapter.edits == adapter.deleted == []


@pytest.mark.asyncio
async def test_ordinary_progress_waits_for_actual_final_delivery(monkeypatch, tmp_path):
    class Agent(LifecycleAgent):
        final_text = "Done."
    runner, adapter = install_configured_runner(monkeypatch, tmp_path, composed_config(cleanup_progress=False), Agent)
    source = SessionSource(platform=Platform.DISCORD, chat_id="thread")
    result = await runner._run_agent(message="human", context_prompt="", history=[], source=source,
                                    session_id="session", session_key="key")
    assert result["final_response"] == "Done."
    assert adapter.deleted == []
    await adapter.send("thread", result["final_response"])
    callback = adapter.pop_post_delivery_callback("key")
    assert callback is not None
    await callback()
    assert [op[0] for op in adapter.operations][-2:] == ["send", "delete"]
    assert adapter.deleted[0]["message_id"] == adapter.sent[0]["message_id"]
    assert adapter.deleted[0]["message_id"] != adapter.sent[-1]["message_id"]


@pytest.mark.asyncio
async def test_silent_cleanup_never_fires_unrelated_post_delivery_callbacks(monkeypatch, tmp_path):
    runner, adapter = install_configured_runner(monkeypatch, tmp_path, composed_config(heartbeat_progress=True))
    calls = []
    adapter.register_post_delivery_callback("key", lambda: calls.append("delivered"))
    await runner._run_agent(message="heartbeat", context_prompt="", history=[],
                            source=SessionSource(platform=Platform.DISCORD, chat_id="thread"),
                            session_id="session", session_key="key", scheduled_heartbeat=True)
    await settle_detached_deletes()
    assert calls == []
    assert adapter.deleted
    assert callable(adapter.pop_post_delivery_callback("key"))


@pytest.mark.asyncio
async def test_queued_refusal_keeps_owned_progress_without_changing_other_callbacks():
    """A refused queued final retains the progress message; sibling callbacks fire as upstream's do."""
    adapter = LifecycleAdapter()
    runner = _make_runner(adapter)
    runner._deliver_queued_first_response = AsyncMock(return_value=False)
    ctx, turn = make_context(runner, adapter, _cleanup_progress=True, _cleanup_adapter=adapter)
    await start_compositor(turn)
    result = {"final_response": "first answer"}
    calls = []
    register_bubble_cleanup(result, ctx)
    adapter.register_post_delivery_callback("key", lambda: calls.append("delivered"), generation=1)
    await runner._run_agent_deliver_first_response(ctx, adapter, result, result, None)
    assert calls == ["delivered"]
    assert adapter.deleted == []


@pytest.mark.asyncio
async def test_two_queued_compositors_cleanup_only_their_own_ids():
    adapter = LifecycleAdapter()
    runner = _make_runner(adapter)
    first, first_runner = make_context(runner, adapter, _cleanup_progress=True, _cleanup_adapter=adapter)
    await start_compositor(first_runner)
    first.tool_progress_enabled = True
    first.progress_mode = "all"
    first_runner.progress_callback("tool.started", "terminal", "one", {"command": "one"})
    first.progress_compositor.absorb(first.progress_queue.get_nowait())
    await first.progress_compositor.flush(force=True)
    async def deliver(text, **kwargs):
        await adapter.send("thread", text)
        return True
    runner._deliver_queued_first_response = deliver
    first_result = {"final_response": "first answer"}
    register_bubble_cleanup(first_result, first)
    await runner._run_agent_deliver_first_response(first, adapter, first_result, {}, None)
    second, second_runner = make_context(runner, adapter, _cleanup_progress=True, _cleanup_adapter=adapter)
    second.run_generation = 2
    first.progress_compositor.closed = True  # the queued follow-up closes its predecessor's message
    await start_compositor(second_runner)
    first.progress_compositor.publish_activity("late first event")
    await first.progress_compositor.flush(force=True)
    assert first.progress_compositor.closed
    second_result = {"final_response": "second answer"}
    register_bubble_cleanup(second_result, second)
    await runner._run_agent_deliver_first_response(second, adapter, second_result, second_result, None)
    sends = [op for op in adapter.operations if op[0] == "send"]
    assert len(sends) == 4
    assert [d["message_id"] for d in adapter.deleted] == [sends[0][1], sends[2][1]]
    assert [op[0] for op in adapter.operations] == ["send", "edit", "send", "delete", "send", "send", "delete"]


@pytest.mark.asyncio
async def test_delivered_terminal_error_cleans_composed_progress():
    adapter = LifecycleAdapter()
    runner = _make_runner(adapter)
    ctx, turn = make_context(runner, adapter, _cleanup_progress=True, _cleanup_adapter=adapter)
    await start_compositor(turn)
    register_bubble_cleanup({"failed": True, "final_response": "Error, retry."}, ctx)
    assert adapter.deleted == []
    await adapter.send("thread", "Error, retry.")
    callback = adapter.pop_post_delivery_callback("key", generation=1)
    assert callback is not None
    await callback()
    assert adapter.deleted == [{"chat_id": "thread", "message_id": adapter.sent[0]["message_id"]}]


@pytest.mark.asyncio
async def test_delete_slowed_by_rate_limit_sleep_is_confirmed_not_retried(monkeypatch):
    """discord.py sleeps out an exhausted bucket inside the delete call after the delete landed: the
    attempt must be allowed to finish (one call, message untracked) instead of being cancelled early
    and retried behind the same bucket."""
    from gateway import run_turn_bubble_cleanup as cleanup

    monkeypatch.setattr(cleanup, "_COMPOSED_DELETE_BUDGET_SECONDS", 2.0)
    monkeypatch.setattr(cleanup, "_COMPOSED_ATTEMPT_TIMEOUT_SECONDS", 0.05, raising=False)
    adapter = LifecycleAdapter()
    runner = _make_runner(adapter)
    ctx, turn = make_context(runner, adapter, _cleanup_progress=True, _cleanup_adapter=adapter)
    await start_compositor(turn)
    calls = []

    async def rate_limited_delete(chat_id, message_id):
        calls.append(message_id)
        await asyncio.sleep(0.2)  # health: allow HX013 -- the in-call rate-limit sleep IS the case
        return True

    adapter.delete_message = rate_limited_delete
    register_bubble_cleanup({"completed": True}, ctx)
    await adapter.pop_post_delivery_callback("key", generation=1)()
    assert calls == [adapter.sent[0]["message_id"]]
    assert ctx._cleanup_msg_ids == []


@pytest.mark.asyncio
async def test_discord_working_formats_initial_edit_and_fallback():
    adapter = LifecycleAdapter()
    ctx, turn = make_context(_make_runner(adapter), adapter)
    ctx.progress_mode = "verbose"
    preview = turn._composed_tool_line("x", "tool_describe", "", {"names": ["web_extract"], "api_key": "sk-" + "A" * 48})
    assert "`tool_describe`" in preview and "`web_extract`" in preview and "A" * 48 not in preview
    bridge = turn._composed_tool_line("x", "tool_call", "", {
        "calls": [{"name": "web_extract", "arguments": {"url": "https://one.test/web_extract"}}],
    })
    assert "`web_extract`" in bridge and "<https://one.test/web_extract>" in bridge
    ctx.progress_mode = "all"
    adapter.platform = Platform.RELAY
    comp = ProgressCompositor(adapter, "thread", platform=Platform.DISCORD)
    comp.publish_activity("https://example.test/?q=!")
    comp.publish_activity("**see https://one.test**, and https://two.test/a, then <https://three.test/a.>")
    comp.publish_activity("**done** https://four.test/a**")
    comp.publish_activity(turn._composed_tool_line("🔧", "web_extract", "https://one.test <https://two.test>", {}))
    await comp.start()
    assert "<https://example.test/?q=!>" in adapter.operations[-1][2]
    assert "**see <https://one.test>**, and <https://two.test/a>," in adapter.operations[-1][2]
    assert "<https://three.test/a.>" in adapter.operations[-1][2]
    assert "**done** <https://four.test/a**>" in adapter.operations[-1][2]
    assert "`web_extract`: <https://one.test> <https://two.test>" in adapter.operations[-1][2]
    ctx.agent_holder[0] = SimpleNamespace(get_activity_summary=lambda: {"last_activity_desc": "tool completed: tool_describe (0.2s)"})
    comp.publish_status(turn._composed_status())
    ctx.agent_holder[0] = SimpleNamespace(get_activity_summary=lambda: {"current_tool": "web_extract, tool_describe"})
    assert "`web_extract`, `tool_describe`" in turn._composed_status()
    comp.publish_activity(turn._composed_tool_line("🔧", "tool_describe", "https://three.test/" + "z" * 3000, {}))
    await comp.flush(force=True)
    kind, _, content = adapter.operations[-1]
    assert kind == "edit" and "tool completed: `tool_describe`" in content
    assert "`tool_describe`:" in content and "three.test" not in content and len(content) <= 2000


def test_tool_events_keep_useful_preview_and_repeated_calls():
    adapter = LifecycleAdapter()
    runner = _make_runner(adapter)
    ctx, turn = make_context(runner, adapter)
    ctx.tool_progress_enabled, ctx.progress_mode = True, "new"
    command = "python -m pytest tests/gateway/test_composed_progress_lifecycle.py --verbose"
    for _ in range(2):
        turn.progress_callback("tool.started", "terminal", "truncated", {"command": command})
    events = [ctx.progress_queue.get_nowait(), ctx.progress_queue.get_nowait()]
    assert all(item[0] == "__tool__" and command in item[1] for item in events)
    assert ctx.progress_queue.empty()


def test_status_uses_same_usage_and_trigger_as_footer(monkeypatch):
    adapter = LifecycleAdapter()
    runner = _make_runner(adapter)
    ctx, turn = make_context(runner, adapter)
    ctx.agent_holder[0] = LifecycleAgent()
    ctx.progress_started_at = 0
    monkeypatch.setattr("gateway.run_turn_runner.time.monotonic", lambda: 600)
    assert turn._composed_status() == "⏳ Working 10m · iteration 5 · `read_file` · context 33.0k/64.0k (52%)"
    ctx.agent_holder[0].context_compressor.last_prompt_tokens = 16000
    assert "context 33.0k/64.0k (52%)" in turn._composed_status()
    comp = ctx.agent_holder[0].context_compressor
    comp.context_length = 1050000
    comp.last_total_tokens = 116000
    comp.threshold_tokens = 231200
    assert "context 116.0k/231.2k (50%)" in turn._composed_status()
    comp.last_total_tokens = 300000
    assert "130%" in turn._composed_status()
    comp.threshold_tokens = None
    assert turn._composed_status().endswith("context 300.0k")
    for invalid in (None, 0, -1, float('nan'), float('inf'), True):
        comp.last_total_tokens = invalid
        assert "context" not in turn._composed_status()


@pytest.mark.asyncio
async def test_header_refreshes_each_minute_without_mutating_activity(monkeypatch):
    import gateway.run_turn_progress as module
    adapter = LifecycleAdapter()
    runner = _make_runner(adapter)
    ctx, turn = make_context(runner, adapter)
    ctx.agent_holder[0] = LifecycleAgent()
    clock = [0.0]
    ctx.progress_started_at = 0
    ctx._run_still_current = lambda: clock[0] < 70
    compositor = ProgressCompositor(adapter, "thread", clock=lambda: clock[0])
    ctx.progress_compositor = compositor
    await compositor.start()
    headers = []
    original_publish = compositor.publish_status
    def publish(text):
        headers.append(text)
        original_publish(text)
    compositor.publish_status = publish
    compositor.publish_activity("Earlier activity")
    real_sleep = asyncio.sleep
    async def tick(_delay):
        clock[0] += 10
        await real_sleep(0)
    monkeypatch.setattr(module.time, "monotonic", lambda: clock[0])
    monkeypatch.setattr(module.asyncio, "sleep", tick)
    await turn._send_composed_progress(adapter)
    assert len(headers) == 2
    assert "Working 0m" in headers[0] and "Working 1m" in headers[1]
    assert list(compositor.activity_items) == ["Earlier activity"]


@pytest.mark.asyncio
async def test_closed_precompression_compositor_is_not_reused_by_same_generation_successor():
    adapter = LifecycleAdapter()
    runner = _make_runner(adapter)
    first, turn = make_context(runner, adapter, _cleanup_progress=True, _cleanup_adapter=adapter)
    await start_compositor(turn)
    runner._session_state("key").turn.progress_compositor = first.progress_compositor
    detach_turn_bubble_delete(first)
    assert first.progress_compositor.closed  # frozen synchronously, before any transport work
    await settle_detached_deletes()
    assert first.progress_compositor.closed and adapter.deleted
    second, successor = make_context(runner, adapter, _cleanup_progress=True, _cleanup_adapter=adapter)
    await start_compositor(successor)
    assert second.progress_compositor is not first.progress_compositor
    assert not second.progress_compositor.closed
    assert len(adapter.sent) == 2
    assert second._cleanup_msg_ids == [adapter.sent[1]["message_id"]]


@pytest.mark.asyncio
async def test_real_queued_followup_deletes_first_progress_before_starting_second(monkeypatch, tmp_path):
    from tests.gateway.test_run_progress_topics import _run_with_agent
    class Agent(LifecycleAgent):
        calls = 0
        def run_conversation(self, *args, **kwargs):
            type(self).calls += 1
            self.final_text = "first answer" if self.calls == 1 else "second answer"
            return super().run_conversation(*args, **kwargs)
    adapter, result = await _run_with_agent(
        monkeypatch, tmp_path, Agent, session_id="queued-lifecycle", pending_text="follow-up",
        config_data=composed_config(), platform=Platform.DISCORD, chat_id="thread",
        thread_id="thread", adapter_cls=LifecycleAdapter,
    )
    assert Agent.calls == 2 and result["final_response"] == "second answer"
    assert len(adapter.sent) == 3
    assert adapter.sent[1]["content"] == "first answer"
    assert adapter.deleted == [{"chat_id": "thread", "message_id": adapter.sent[0]["message_id"]}]
    first_delete = next(i for i, op in enumerate(adapter.operations) if op[0] == "delete")
    second_send = next(i for i, op in enumerate(adapter.operations) if op[0] == "send" and op[1] == adapter.sent[2]["message_id"])
    assert first_delete < second_send
    await adapter.send("thread", result["final_response"])
    callback = adapter.pop_post_delivery_callback("agent:main:discord:group:thread:thread")
    assert callback is not None
    await callback()
    assert [item["message_id"] for item in adapter.deleted] == [adapter.sent[0]["message_id"], adapter.sent[2]["message_id"]]


@pytest.mark.parametrize("succeeded", [True, False])
def test_compression_savings_require_a_new_completed_compression(succeeded):
    from agent.conversation_compression import COMPACTION_STATUS, COMPACTION_DONE_STATUS
    adapter = LifecycleAdapter()
    runner = _make_runner(adapter)
    ctx, turn = make_context(runner, adapter)
    ctx.agent_holder[0] = LifecycleAgent()
    compressor = ctx.agent_holder[0].context_compressor
    compressor.compression_count = 1
    compressor._last_compression_savings_pct = 50.0
    turn._status_callback_sync("info", COMPACTION_STATUS)
    if succeeded:
        compressor.compression_count += 1
    turn._status_callback_sync("compacted", COMPACTION_DONE_STATUS)
    assert "Compacting context" in ctx.progress_queue.get_nowait()[1]
    done = ctx.progress_queue.get_nowait()[1]
    assert ("context saved 50%" in done) is succeeded
    assert ctx.progress_compression_count is None


@pytest.mark.parametrize("tool,args", [
    ("terminal", {"command": "git status\r\npython -m pytest --verbose\n"}),
    ("execute_code", {"code": "from hermes_tools import read_file\nprint(read_file('gateway/run_turn.py'))"}),
    ("web", {"search_query": [{"q": "Hermes progress lifecycle"}]}),
])
def test_previews_preserve_commands_code_and_unknown_tool_arguments(tool, args):
    adapter = LifecycleAdapter()
    runner = _make_runner(adapter)
    ctx, turn = make_context(runner, adapter)
    text = turn._progress_build_message(tool, "shortened upstream preview", args)
    assert f"`{tool}`:" in text
    assert "shortened upstream preview" not in text
    expected = next(iter(args.values())) if tool != "web" else "Hermes progress lifecycle"
    expected = " ".join(expected.splitlines())
    assert isinstance(text, str) and expected in text
    assert "\n" not in text and "\r" not in text
    if tool == "terminal":
        assert "\r\n" in args["command"]  # Executable bytes were not rewritten.


@pytest.mark.asyncio
@pytest.mark.parametrize("enabled", [True, False, "off"])
async def test_preagent_heartbeat_progress_setting_includes_hold_expiry(enabled):
    from gateway.run import HygieneTurnHoldExceeded
    from tests.gateway.test_compression_progress import hygiene_display_runner
    adapter = LifecycleAdapter()
    runner, args = hygiene_display_runner(adapter)
    hs = runner._hmwa_hygiene_settings.return_value
    hs.data = composed_config(heartbeat_progress=enabled)
    hs.failure_cooldown_seconds = -1
    args[0]._heartbeat_session_id = "session"
    runner._hmwa_hygiene_stamp = lambda *a: None
    runner._hmwa_hygiene_defer_cleanup = lambda *a: None
    runner._hmwa_hygiene_notify = AsyncMock()
    attempts = []
    async def hold(attempt, *unused):
        attempts.append(attempt)
        if attempt.progress_compositor is not None:
            await attempt.progress_compositor._start_task  # the concurrent initial send
        attempt.agent = SimpleNamespace(session_id="session")
        attempt.future = SimpleNamespace(add_done_callback=lambda cb: None)
        attempt.commit_fence = SimpleNamespace(commit_watermark_fenced=True, is_cancelled=False)
        with pytest.raises(HygieneTurnHoldExceeded):
            await runner._hmwa_hygiene_on_turn_hold(attempt, hs, args[2], "key", args[1])
    runner._hmwa_hygiene_detached_attempt = hold
    history = copy.deepcopy(args[4])
    assert await runner._hmwa_run_session_hygiene(*args) == history
    await settle_hold_expiry_flushes()
    assert len(attempts) == 1
    if enabled is True:
        assert len(adapter.sent) == 1 and adapter.edits
        assert "Compression still running" in adapter.edits[-1]["content"]
    else:
        assert attempts[0].progress_suppressed is True
        assert adapter.sent == adapter.edits == adapter.deleted == []
    runner._hmwa_hygiene_notify.assert_not_awaited()


@pytest.mark.parametrize("tool,args,expected", [
    ("read_file", {"path": "C:/a/long/project/source.py", "offset": 20, "limit": 30}, "source.py"),
    ("web_fetch", {"url": "https://example.com/a-long-document"}, "https://example.com/a-long-document"),
])
def test_previews_keep_file_url_targets_and_do_not_mutate_arguments(tool, args, expected):
    runner = _make_runner(LifecycleAdapter())
    ctx, turn = make_context(runner, runner.adapters[Platform.DISCORD])
    original = copy.deepcopy(args)
    text = turn._progress_build_message(tool, "short", args)
    assert expected in text and args == original
    ctx.user_config = composed_config(tool_preview_length=12)
    clipped = turn._progress_build_message(tool, "short", args)
    assert clipped.endswith("…") and args == original


def connect_discord(adapter, home, bot=42):
    from plugins.platforms.discord.recovery import DiscordRecoveryStore
    from gateway import delegation_progress
    adapter._client = SimpleNamespace(user=SimpleNamespace(id=bot))
    adapter._discord_recovery_store = DiscordRecoveryStore(home)
    delegation_progress.restore(adapter)
    return adapter


async def sweep(adapter):
    from gateway import delegation_progress
    await delegation_progress.check_waits(adapter)
    await settle_detached_deletes()


REMINDER = '["plugin","whoop-closeout-reminder","key","nonce"]'


@pytest.mark.asyncio
@pytest.mark.parametrize("identity", [None, REMINDER, '["plugin","new-reminder","key","nonce"]'])
async def test_plugin_only_delivers_the_finished_reminder(monkeypatch, tmp_path, identity):
    class Reminder(LifecycleAgent):
        final_text = "Reminder ready"
    runner, adapter = install_configured_runner(monkeypatch, tmp_path, composed_config(), Reminder)
    result = await runner._run_agent(message="check", context_prompt="", history=[],
                                    source=SessionSource(platform=Platform.DISCORD, chat_id="thread"),
                                    session_id="session", session_key="key", inbound_message_id=identity,
                                    automation_metadata={"hermes_plugin_injection": True} if identity is None else None)
    from gateway.platforms.event import MessageEvent
    from gateway.session_ingress import deliver_response
    event = MessageEvent(text="check", source=SessionSource(platform=Platform.DISCORD, chat_id="thread"),
                         internal=True, message_id=identity,
                         metadata={"gateway_session_key": "key", "hermes_plugin_injection": identity is None})
    from gateway.platforms.helpers import typing_refresh_wanted
    assert not typing_refresh_wanted(adapter, event)
    assert await deliver_response(adapter, event, "key", result["final_response"])
    assert [(op, content) for op, _, content in adapter.operations] == [("send", "Reminder ready")]


@pytest.mark.asyncio
@pytest.mark.parametrize("expire", [True, False])
async def test_delegation_retains_one_message_until_return_or_silence(monkeypatch, tmp_path, expire):
    runner, adapter = install_configured_runner(monkeypatch, tmp_path, composed_config())
    args = dict(_cleanup_progress=True, _cleanup_adapter=adapter, session_id="parent")
    ctx, turn = make_context(runner, adapter, **args)
    first = turn.start_progress_compositor()
    assert first.message_id is None
    first.pending_delegations.add("child")
    register_bubble_cleanup({"completed": True}, ctx)
    await adapter.pop_post_delivery_callback("key")()
    assert not adapter.deleted
    assert "Waiting" in adapter.edits[-1]["content"]
    if expire:
        adapter._delegation_waits[first.message_id].activity -= 601
        await sweep(adapter)
        await sweep(adapter)
        assert not adapter.deleted and len(adapter.sent) == 1
        assert [e["message_id"] for e in adapter.edits if "interrupted" in e["content"]] == [first.message_id]
    else:
        follow, resume = make_context(runner, adapter, **args,
                                      inbound_message_ids=['["async_delegation","child",""]'])
        inherited = resume.start_progress_compositor()
        assert inherited.message_id == first.message_id
        register_bubble_cleanup({"completed": True}, follow)
        await adapter.pop_post_delivery_callback("key")()
        assert len(adapter.sent) == len(adapter.deleted) == 1


@pytest.mark.asyncio
async def test_launch_and_return_share_one_discord_message(monkeypatch, tmp_path):
    class Agent(LifecycleAgent):
        final_text = "Done."

        def run_conversation(self, message, **kwargs):
            if message == "launch":
                self._on_delegation("child")
            return super().run_conversation(message, **kwargs)

    runner, adapter = install_configured_runner(monkeypatch, tmp_path, composed_config(), Agent)
    source = SessionSource(platform=Platform.DISCORD, chat_id="thread")
    for text, identity in (("launch", "123"), ("answer", '["async_delegation","child",""]')):
        await runner._run_agent(message=text, context_prompt="", history=[], source=source,
                                session_id="parent", session_key="key", inbound_message_id=identity)
        assert not adapter.deleted
        await adapter.pop_post_delivery_callback("key")()
    assert len(adapter.sent) == 1
    assert adapter.deleted == [{"chat_id": "thread", "message_id": adapter.sent[0]["message_id"]}]


@pytest.mark.asyncio
async def test_closeout_skips_preagent_compaction_progress():
    from tests.gateway.test_compression_progress import hygiene_display_runner
    adapter = LifecycleAdapter()
    runner, args = hygiene_display_runner(adapter)
    hs = runner._hmwa_hygiene_settings.return_value
    hs.data = composed_config()
    args[0].message_id = REMINDER
    attempt = SimpleNamespace(progress_compositor=None)
    runner._hmwa_hygiene_start_progress(attempt, hs, args[0], args[1], "key", 1)
    assert attempt.progress_suppressed and attempt.progress_compositor is None


@pytest.mark.asyncio
async def test_grouped_return_after_restart_reuses_only_its_own_message(monkeypatch, tmp_path):
    from gateway import delegation_progress as progress
    runner, adapter = install_configured_runner(monkeypatch, tmp_path, composed_config())
    connect_discord(adapter, tmp_path)
    ctx, turn = make_context(runner, adapter, session_id="parent", _cleanup_progress=True, _cleanup_adapter=adapter)
    first = await start_compositor(turn)
    first.pending_delegations = {"a", "b"}
    register_bubble_cleanup({"completed": True}, ctx)
    await adapter.pop_post_delivery_callback("key")()
    assert not connect_discord(LifecycleAdapter(), tmp_path / "other")._delegation_waits
    assert not connect_discord(LifecycleAdapter(), tmp_path, 43)._delegation_waits
    restored = LifecycleAdapter()
    progress.restore(restored)  # before Discord has published the bot ID
    connect_discord(restored, tmp_path)
    ids = ['["async_delegation","a",""]', '["async_delegation","b",""]']
    assert progress.reclaim(restored, "other", 2, ids) is None
    assert progress.reclaim(restored, "key", 2, ["123"]) is None
    resumed = progress.reclaim(restored, "key", 2, ids)
    assert resumed.message_id == first.message_id and not resumed.pending_delegations
    assert progress.reclaim(restored, "key", 3, ids) is None
    # Crash during the return turn, before the final answer could be delivered.
    restarted = connect_discord(LifecycleAdapter(), tmp_path)
    await sweep(restarted)
    assert not restarted.operations
    assert progress.reclaim(restarted, "key", 4, ids).message_id == first.message_id


@pytest.mark.asyncio
@pytest.mark.parametrize("interrupted", [False, True])
async def test_undelivered_return_can_reclaim_original_message(monkeypatch, tmp_path, interrupted):
    from gateway import delegation_progress as progress
    from gateway.platforms.base_post_delivery import delivery_confirmed
    runner, adapter = install_configured_runner(monkeypatch, tmp_path, composed_config())
    ctx, turn = make_context(runner, adapter, _cleanup_progress=True, _cleanup_adapter=adapter)
    msg = await start_compositor(turn)
    msg.pending_delegations = {"a"}
    progress.park(msg)
    ids = ['["async_delegation","a",""]']
    ctx.progress_compositor = progress.reclaim(adapter, "key", 2, ids)
    register_bubble_cleanup({"interrupted": interrupted}, ctx)
    if not interrupted:
        token = delivery_confirmed.set(False)
        try:
            await adapter.pop_post_delivery_callback("key")()
        finally:
            delivery_confirmed.reset(token)
    await sweep(adapter)
    assert not adapter.deleted
    assert progress.reclaim(adapter, "key", 3, ids).message_id == msg.message_id


@pytest.mark.asyncio
@pytest.mark.parametrize("children", [{"child"}, {"child", "quiet"}])
async def test_completed_child_waits_for_the_turn_ahead_of_it(monkeypatch, children):
    from gateway import delegation_progress as progress
    from tools import async_delegation
    adapter = LifecycleAdapter()
    msg = ProgressCompositor(adapter, "thread", session_key="key")
    msg.message_id = "123"
    msg.pending_delegations = children
    progress.park(msg)
    now = time.time()
    monkeypatch.setattr(progress, "time", SimpleNamespace(time=lambda: now + 602))
    monkeypatch.setattr(async_delegation, "_records", {"child": {"completed_at": now}})
    adapter._active_sessions["key"] = asyncio.Event()
    ids = ['["async_delegation","other",""]', '["async_delegation","child",""]']
    adapter._pending_messages["key"] = SimpleNamespace(message_id=ids[0], metadata={"automation_identities": ids})
    await sweep(adapter)
    assert not adapter.operations
    assert progress.reclaim(adapter, "key", 2, ids).message_id == "123"


@pytest.mark.asyncio
async def test_only_matching_durable_return_delays_expiry(monkeypatch, tmp_path):
    from gateway import delegation_progress as progress
    adapter = connect_discord(LifecycleAdapter(), tmp_path)
    adapter.gateway_runner = SimpleNamespace(
        session_authority=SimpleNamespace(db=SimpleNamespace(db_path=tmp_path / "state.db")),
        _overflow_queue=lambda key: [],
    )
    msg = ProgressCompositor(adapter, "thread", session_key="key")
    msg.message_id = "123"
    msg.pending_delegations = {"child"}
    progress.park(msg)
    now = time.time()
    monkeypatch.setattr(progress, "time", SimpleNamespace(time=lambda: now + 602))
    ids = ['["async_delegation","other",""]', '["async_delegation","child",""]']
    envelope = {"route": "key", "automation": {"identity": ids[0], "identities": ids}}
    row = {"status": "queued", "payload": {"native_text_v1": envelope}}
    # The admission query prefilters serialized payloads by substring.
    unrelated = {"status": "queued", "payload": {"text": "explain native_text_v1"}}
    monkeypatch.setattr("hermes_state_runtime.pending_native_admissions", lambda db: [unrelated, row])
    await sweep(adapter)
    assert not adapter.operations
    ids.pop()
    await sweep(adapter)
    assert "interrupted" in adapter.edits[0]["content"]


@pytest.mark.asyncio
async def test_unrelated_work_cannot_mask_a_lost_child(monkeypatch):
    from gateway import delegation_progress as progress
    adapter = LifecycleAdapter()
    msg = ProgressCompositor(adapter, "thread", session_key="key")
    msg.message_id = "123"
    msg.pending_delegations = {"missing"}
    progress.park(msg)
    now = time.time()
    monkeypatch.setattr(progress, "time", SimpleNamespace(time=lambda: now + 602))
    adapter._active_sessions["key"] = asyncio.Event()
    adapter._pending_messages["key"] = SimpleNamespace(message_id="789", metadata={})
    await sweep(adapter)
    assert "interrupted" in adapter.edits[0]["content"]


@pytest.mark.asyncio
async def test_late_send_belongs_to_the_pending_delegation():
    from gateway import delegation_progress as progress
    adapter = LifecycleAdapter()
    msg = ProgressCompositor(adapter, "thread", session_key="key")
    progress.track_launch(msg, "child")
    send = asyncio.get_running_loop().create_future()
    msg._hand_off_late_send(send, "Working")
    msg.closed = True
    asyncio.get_running_loop().call_soon(send.set_result, SendResult(success=True, message_id="123"))
    await msg._delete_when_landed(send)
    assert not adapter.deleted
    assert progress.reclaim(adapter, "key", 2, ['["async_delegation","child",""]']).message_id == "123"


@pytest.mark.asyncio
async def test_dispatch_survives_interrupted_launch_and_discarded_return(tmp_path):
    from gateway import delegation_progress as progress
    adapter = connect_discord(LifecycleAdapter(), tmp_path)
    msg = ProgressCompositor(adapter, "thread", session_key="key")
    progress.track_launch(msg, "a")
    await msg.start()
    progress.track_launch(msg, "b")
    # No parent cleanup callback ran before the restart.
    restored = connect_discord(LifecycleAdapter(), tmp_path)
    ids = ['["async_delegation","a",""]']
    first = progress.reclaim(restored, "key", 2, ids)
    assert first.message_id == msg.message_id
    restored.gateway_runner = SimpleNamespace(_is_session_run_current=lambda key, gen: gen == 3)
    retry = progress.reclaim(restored, "key", 3, ids)
    assert retry.message_id == first.message_id
    held, retired = progress.finish_return(retry, True)
    assert held.pending_delegations == {"b"} and not retired
    after = connect_discord(LifecycleAdapter(), tmp_path)
    await sweep(after)
    assert not after.deleted
    assert progress.reclaim(after, "key", 4, ['["async_delegation","b",""]']).message_id == msg.message_id


@pytest.mark.asyncio
async def test_verified_progress_survives_restart_without_resetting_timeout(monkeypatch, tmp_path):
    from tools import async_delegation
    from gateway import delegation_progress as progress
    adapter = connect_discord(LifecycleAdapter(), tmp_path)
    msg = ProgressCompositor(adapter, "thread", session_key="key")
    msg.message_id = "123"
    msg.pending_delegations.add("lost")
    progress.park(msg)
    start = time.time()
    monkeypatch.setattr(progress, "time", SimpleNamespace(time=lambda: start + 700))
    monkeypatch.setattr(async_delegation, "_records", {"lost": {"_progress_ts": start + 500}})
    await sweep(adapter)
    assert not adapter.operations
    monkeypatch.setattr(async_delegation, "_records", {})
    restored = connect_discord(LifecycleAdapter(), tmp_path)
    await sweep(restored)
    assert not restored.operations
    monkeypatch.setattr(progress, "time", SimpleNamespace(time=lambda: start + 1101))
    await sweep(restored)
    assert not restored.sent and not restored.deleted
    assert "interrupted" in restored.edits[-1]["content"]


@pytest.mark.asyncio
@pytest.mark.parametrize("pending", [set(), {"c"}])
async def test_grouped_wake_retires_extra_message_and_preserves_unfinished_child(monkeypatch, tmp_path, pending):
    from gateway import delegation_progress as progress
    runner, adapter = install_configured_runner(monkeypatch, tmp_path, composed_config())
    for ids in ({"a"}, {"b"} | pending):
        ctx, turn = make_context(runner, adapter, session_id="parent", _cleanup_progress=True, _cleanup_adapter=adapter)
        msg = await start_compositor(turn)
        msg.pending_delegations = ids
        register_bubble_cleanup({"completed": True}, ctx)
        await adapter.pop_post_delivery_callback("key")()
    resumed = progress.reclaim(adapter, "key", 3, ['["async_delegation","a",""]', '["async_delegation","b",""]'])
    assert resumed.pending_delegations == pending
    await sweep(adapter)
    assert not adapter.deleted
    ctx.progress_compositor = resumed
    register_bubble_cleanup({"completed": True}, ctx)
    await adapter.pop_post_delivery_callback("key")()
    expected = {msg.message_id} if pending else {msg.message_id, resumed.message_id}
    assert {d["message_id"] for d in adapter.deleted} == expected
    assert len(adapter.sent) == 2 and resumed.message_id != msg.message_id


@pytest.mark.asyncio
@pytest.mark.parametrize("delivered", [True, False])
async def test_discord_cleanup_retries_after_restart_and_never_repeats_notice(monkeypatch, tmp_path, delivered):
    from gateway import delegation_progress as progress
    adapter = connect_discord(LifecycleAdapter(), tmp_path)
    msg = ProgressCompositor(adapter, "thread", session_key="key")
    msg.message_id = "123"
    msg.pending_delegations = {"x"}
    progress.park(msg)
    now = time.time()
    monkeypatch.setattr(progress, "time", SimpleNamespace(time=lambda: now + 602))
    from tools import async_delegation
    monkeypatch.setattr(async_delegation, "_records", {"x": {"completed_at": now}})
    resumed = progress.reclaim(adapter, "key", 2, ['["async_delegation","x",""]'])
    progress.finish_return(resumed, delivered)
    monkeypatch.setattr(progress, "time", SimpleNamespace(time=lambda: now + 1204))
    adapter.delete_message = AsyncMock(side_effect=TimeoutError)
    adapter.edit_message = AsyncMock(return_value=SendResult(success=False, error_kind="transient"))
    await sweep(adapter)
    assert not adapter.sent
    restored = connect_discord(LifecycleAdapter(), tmp_path)
    await sweep(restored)
    assert not restored.sent
    if delivered:
        assert len(restored.deleted) == 1 and not restored.edits
    else:
        assert not restored.deleted and "interrupted" in restored.edits[0]["content"]
    assert not connect_discord(LifecycleAdapter(), tmp_path)._delegation_waits


@pytest.mark.asyncio
async def test_queued_grouped_return_claims_sibling_working_message(monkeypatch, tmp_path):
    from gateway.platforms.event import MessageEvent
    runner, adapter = install_configured_runner(monkeypatch, tmp_path, composed_config())
    ctx, turn = make_context(runner, adapter, session_id="parent", _cleanup_progress=True, _cleanup_adapter=adapter)
    ctx.session_key = runner._session_key_for_source(ctx.source)
    held = await start_compositor(turn)
    held.pending_delegations = {"sibling"}
    register_bubble_cleanup({"completed": True}, ctx)
    await adapter.pop_post_delivery_callback(ctx.session_key)()
    ids = ['["async_delegation","first",""]', '["async_delegation","sibling",""]']
    adapter._pending_messages[ctx.session_key] = MessageEvent(
        text="results", source=ctx.source, internal=True, message_id=ids[0],
        metadata={"automation_identities": ids})
    await runner._run_agent(message="unrelated", context_prompt="", history=[], source=ctx.source,
                            session_id="parent", session_key=ctx.session_key)
    assert all(d["message_id"] != held.message_id for d in adapter.deleted)
    await adapter.pop_post_delivery_callback(ctx.session_key)()
    assert adapter.deleted[-1]["message_id"] == held.message_id
    assert not adapter._delegation_waits
    assert len(adapter.sent) == 3  # parked status, unrelated status and first answer
    assert any(edit["message_id"] == held.message_id and "`terminal`:" in edit["content"] for edit in adapter.edits)
