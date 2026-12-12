"""A model-only gateway note must survive finalization for token accounting."""

from contextlib import ExitStack, contextmanager
from functools import wraps

import pytest
from openai.types.chat import ChatCompletion

from agent import conversation_loop, model_metadata_http
from agent.model_metadata import estimate_messages_tokens_rough
from agent.usage_anchor import anchored_context_tokens, persisted_anchor_tokens
from gateway.config import GatewayConfig, Platform
from gateway.platforms.event import MessageEvent
from gateway.run import GatewayRunner
from gateway.run_inbound import discord_triggering_note
from gateway.run_turn_runner import TurnRunner
from gateway.session import SessionSource, SessionStore
from gateway.turn_context import TurnContext
from hermes_constants import get_hermes_home
from run_agent import AIAgent


@contextmanager
def _session(runner, source):
    store = runner.session_store = SessionStore(get_hermes_home() / "sessions", runner.config)
    with ExitStack() as cleanup, model_metadata_http.offline():
        cleanup.callback(store.close_all_db_handles)
        entry = store.get_or_create_session(source)
        agent = AIAgent(
            api_key="test-key", base_url="http://127.0.0.1:1/v1", provider="openai-compat",
            model=runner._model, api_mode="chat_completions", platform=source.platform.value,
            enabled_toolsets=[], quiet_mode=True, skip_context_files=True, skip_memory=True,
            skip_background_review=True, save_trajectories=False, session_id=entry.session_id,
            session_db=store.persistence, persistence=store.persistence,
        )
        cleanup.callback(agent.close)
        agent._end_session_on_close = False
        agent._cached_system_prompt = "Test session"
        yield entry, agent


async def _turn(runner, entry, agent, event, *, cached=False):
    history = runner.session_store.load_transcript(entry.session_id)
    text = await runner._prepare_inbound_message_text(event=event, source=event.source, history=history)
    message, authored, timestamp = runner._hmwa_apply_message_timestamp(event, text)
    turn = TurnRunner(runner, TurnContext(
        source=event.source, history=history, user_config={}, session_key=entry.session_key,
        session_id=entry.session_id, inbound_message_id=event.message_id, message=message,
        persist_user_message=authored, persist_user_timestamp=timestamp,
    ))
    replay, observed, _ = turn._load_turn_history(agent, cached)
    result = turn._run_conversation_with_approval(agent, replay, observed, *turn._prepare_turn_message(replay))
    assert result["completed"], result
    return result["messages"]


@pytest.mark.asyncio
@pytest.mark.parametrize("platform, cached, model_note", [
    pytest.param(Platform.DISCORD, False, None, id="discord-reloaded"),
    pytest.param(Platform.DISCORD, True, None, id="discord-cached"),
    pytest.param(Platform.TELEGRAM, False, "[Model switched]", id="telegram-model-switch"),
    pytest.param(Platform.TELEGRAM, False, None, id="plain-telegram"),
])
async def test_gateway_usage_survives_finalization_and_reload(monkeypatch, platform, cached, model_note):
    monkeypatch.setattr("gateway.session._discord_tools_loaded", lambda: True)
    monkeypatch.setattr("agent.title_generator.maybe_auto_title", lambda *args, **kwargs: None)
    runner = object.__new__(GatewayRunner)
    runner.config = GatewayConfig(group_sessions_per_user=False)
    runner.adapters = {}
    runner._model = "test-model"
    runner._base_url = ""
    source = SessionSource(platform=platform, chat_id="dm1", user_id="u1")
    first = MessageEvent(text="first", source=source, message_id="123456789012345678")
    second = MessageEvent(text="second", source=source, message_id="123456789012345679")
    requests = []
    measurements = []
    assemble = conversation_loop.assemble_api_request

    @wraps(assemble)
    def measure(agent, **kwargs):
        request = assemble(agent, **kwargs)
        delta = estimate_messages_tokens_rough(kwargs["messages"][-1:])
        measurements.append((request.request_pressure_tokens, delta))
        return request

    def respond(self, kwargs, **unused):
        requests.append([m for m in kwargs["messages"] if m["role"] == "user"])
        return ChatCompletion.model_validate({
            "id": "stub", "object": "chat.completion", "created": 1, "model": runner._model,
            "choices": [{"index": 0, "finish_reason": "stop", "message": {"role": "assistant", "content": "Done."}}],
            "usage": {"prompt_tokens": 12_000, "completion_tokens": 37, "total_tokens": 12_037},
        })

    monkeypatch.setattr(conversation_loop, "assemble_api_request", measure)
    monkeypatch.setattr(AIAgent, "_interruptible_api_call", respond)
    monkeypatch.setattr(AIAgent, "_interruptible_streaming_api_call", respond)
    with _session(runner, source) as (entry, agent):
        if model_note:
            runner._pending_model_notes = {entry.session_key: model_note}
        final = await _turn(runner, entry, agent, first)
        anchor = agent._usage_anchor
        rows = runner.session_store.load_transcript(entry.session_id)
        db = runner.session_store.persistence
        idle = persisted_anchor_tokens(db, entry.session_id, rows, persistence=db)
        if cached:
            await _turn(runner, entry, agent, second, cached=True)
    if not cached:
        with _session(runner, source) as (resumed, agent):
            assert resumed.session_id == entry.session_id
            await _turn(runner, resumed, agent, second)

    note = discord_triggering_note(first.message_id) if platform == Platform.DISCORD else model_note
    sent = f"{note}\n\nfirst" if note else "first"
    assert requests[0][0]["content"] == requests[1][0]["content"] == sent
    for history in (final, rows):
        user = next(m for m in history if m["role"] == "user")
        assert user["content"] == first.text
        if note:
            assert user["api_content"] == sent
    pressure, follow_up = measurements[1]
    assert pressure == 12_037 + follow_up
    assert idle == anchored_context_tokens(final, anchor) == 12_037

    # Changing what the provider sees must still invalidate the priced prefix.
    user = next(m for m in rows if m["role"] == "user")
    user["api_content" if note else "content"] = "rewritten"
    assert anchored_context_tokens(rows, anchor) is None
