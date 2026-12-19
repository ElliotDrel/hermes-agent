"""The Discord ``[Triggering message id: …]`` note is a model instruction: it rides the
API-bound user message but must never be persisted as the user row's ``content``
(every transcript surface rendered it as if the user typed it).
"""
from contextlib import ExitStack
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest
from openai.types.chat import ChatCompletion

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


def _runner() -> GatewayRunner:
    runner = object.__new__(GatewayRunner)
    runner.config = GatewayConfig(group_sessions_per_user=False)
    runner.adapters = {}
    runner._model = "test-model"
    runner._base_url = ""
    return runner


def _discord_source() -> SessionSource:
    return SessionSource(platform=Platform.DISCORD, chat_id="dm1", chat_type="dm", user_id="u1", user_name="Owen")


@pytest.mark.asyncio
async def test_discord_note_rides_model_text_but_not_persisted_content(monkeypatch):
    """Real inbound prep → persist seam: the model sees the note (outermost, ahead of the reply
    pointer); the durable row keeps the reply pointer and the authored text only."""
    monkeypatch.setattr("gateway.session._discord_tools_loaded", lambda: True)
    runner = _runner()
    source = _discord_source()
    event = MessageEvent(
        text="yes do that", source=source, message_id="1550380365858865157",
        reply_to_message_id="1550380365858865156", reply_to_text="Create a project plan for Q4",
    )

    model_text = await runner._prepare_inbound_message_text(event=event, source=source, history=[])
    message_text, persist_user_message, _ts = runner._hmwa_apply_message_timestamp(event, model_text)

    note = discord_triggering_note("1550380365858865157")
    assert message_text.startswith(f"{note}\n\n[Replying to: \"Create a project plan for Q4\"]")
    assert persist_user_message == '[Replying to: "Create a project plan for Q4"]\n\nyes do that'

    # Control: a turn without a platform message id (desktop relay) persists byte-identical text.
    relay = MessageEvent(text="plain relay turn", source=source, message_id=None)
    relay_text = await runner._prepare_inbound_message_text(event=relay, source=source, history=[])
    _, relay_persist, _ = runner._hmwa_apply_message_timestamp(relay, relay_text)
    assert relay_persist == "plain relay turn" == relay_text


async def _discord_turn(runner, source, entry, agent, text, message_id, *, reused=False):
    rows = runner.session_store.load_transcript(entry.session_id)
    event = MessageEvent(text=text, source=source, message_id=message_id)
    model_text = await runner._prepare_inbound_message_text(event=event, source=source, history=rows)
    message, authored, timestamp = runner._hmwa_apply_message_timestamp(event, model_text)
    turn = TurnRunner(runner, TurnContext(
        source=source, history=rows, user_config={}, session_key=entry.session_key,
        session_id=entry.session_id, inbound_message_id=message_id, message=message,
        persist_user_message=authored, persist_user_timestamp=timestamp,
    ))
    history, observed, _ = turn._load_turn_history(agent, reused)
    result = turn._run_conversation_with_approval(agent, history, observed, *turn._prepare_turn_message(history))
    assert result["completed"]
    return result["messages"]


@pytest.mark.asyncio
@pytest.mark.parametrize("cached", [False, True], ids=["resumed", "cached"])
async def test_discord_usage_survives_authored_text_restore_and_reload(monkeypatch, cached):
    monkeypatch.setattr("gateway.session._discord_tools_loaded", lambda: True)
    monkeypatch.setattr("agent.title_generator.maybe_auto_title", lambda *args, **kwargs: None)
    runner, source = _runner(), _discord_source()
    requests = []

    def open_session(stack):
        store = runner.session_store = SessionStore(get_hermes_home() / "sessions", runner.config)
        stack.callback(store.close_all_db_handles)
        entry = store.get_or_create_session(source)
        agent = AIAgent(
            api_key="stub", base_url="http://127.0.0.1:1/v1", provider="openai-compat",
            model="test-model", api_mode="chat_completions", platform="discord", enabled_toolsets=[],
            quiet_mode=True, skip_context_files=True, skip_memory=True, skip_background_review=True,
            save_trajectories=False, session_db=store.persistence, persistence=store.persistence,
            session_id=entry.session_id,
        )
        agent._end_session_on_close = False
        stack.callback(agent.close)
        agent._cached_system_prompt = "Stable system prompt."

        def respond(kwargs, **unused):
            first = next(m for m in kwargs["messages"] if m["role"] == "user")
            requests.append((first["content"], agent._request_pressure_anchored))
            return ChatCompletion.model_validate({
                "id": "chatcmpl-stub", "object": "chat.completion", "created": 1, "model": "test-model",
                "choices": [{"index": 0, "finish_reason": "stop", "message": {"role": "assistant", "content": "Done."}}],
                "usage": {"prompt_tokens": 12_000, "completion_tokens": 37, "total_tokens": 12_037},
            })

        monkeypatch.setattr(agent, "_interruptible_streaming_api_call", respond)
        monkeypatch.setattr(agent, "_interruptible_api_call", respond)
        return entry, agent

    with ExitStack() as stack:
        entry, agent = open_session(stack)
        sid = entry.session_id
        mid = "123456789012345678"
        final = await _discord_turn(runner, source, entry, agent, "first", mid)
        anchor = agent._usage_anchor
        wire = requests[0][0]
        assert wire.startswith(discord_triggering_note(mid))
        if not cached:
            stack.close()
            entry, agent = open_session(stack)
            assert entry.session_id == sid
        store = runner.session_store
        rows = store.load_transcript(sid)
        for messages in (final, rows):
            user = next(m for m in messages if m["role"] == "user")
            assert user["content"] == "first"
            assert user["api_content"] == wire
        idle = persisted_anchor_tokens(store.persistence, sid, rows, persistence=store.persistence)
        await _discord_turn(runner, source, entry, agent, "second", "123456789012345679", reused=cached)
        assert requests == [(wire, False), (wire, True)]
        assert idle == anchored_context_tokens(final, anchor) == 12_037


@pytest.mark.asyncio
async def test_queued_followup_persists_authored_text():
    """The in-band queued follow-up runs the same inbound prep; its recursive ``_run_agent`` must
    carry the clean persist text too, or a queued Discord turn re-persists the note."""
    runner = _runner()
    runner._MAX_INTERRUPT_DEPTH = 8
    runner._run_agent = AsyncMock(return_value={"final_response": "done", "messages": []})
    runner._run_agent_deliver_first_response = AsyncMock()
    runner._is_goal_continuation_event = MagicMock(return_value=False)
    runner._session_key_for_source = MagicMock(return_value="agent:main:discord:dm:dm1")
    note = discord_triggering_note("6002")
    runner._prepare_profile_scoped_inbound_message_text = AsyncMock(return_value=f"{note}\n\nthe follow-up")
    runner._reply_anchor_for_event = MagicMock(return_value=None)
    runner._delivery_adapter_for = MagicMock(return_value=None)
    runner._refresh_agent_cache_message_count = AsyncMock()
    runner._is_session_run_current = MagicMock(return_value=True)  # this turn still owns the session
    source = _discord_source()
    turn_ctx = SimpleNamespace(
        source=source, session_id="sid", session_key="agent:main:discord:dm:dm1", run_generation=1,
        _interrupt_depth=0, history=[], _status_thread_metadata=None, context_prompt=None,
        result_holder=[None],
    )
    pending_event = SimpleNamespace(
        source=source, message_id="6002", channel_prompt=None, message_type=None, internal=False, metadata={},
        reply_expected=None,
    )

    await GatewayRunner._run_agent_queued_followup(
        runner, turn_ctx, adapter=None, pending="hi again", pending_event=pending_event,
        response="resp", result={"interrupted": True, "messages": []}, stream_task=None,
    )

    kwargs = runner._run_agent.await_args.kwargs
    assert kwargs["message"] == f"{note}\n\nthe follow-up"
    assert kwargs["persist_user_message"] == "the follow-up"
