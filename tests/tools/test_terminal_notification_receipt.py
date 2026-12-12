import json
from types import SimpleNamespace

import pytest

from agent.completion_notices.rendering import should_surface_notification
from agent.delegation_context import delegated_child_context
from terminal_backends.process_registry import ProcessSession, process_registry
from tools import terminal_tool as terminal
from tools.calls import handle_function_call


def _dispatch(**kwargs):
    return json.loads(handle_function_call(
        "terminal", {"command": "echo ready", **kwargs}, task_id="sa-receipt",
        skip_pre_tool_call_hook=True, skip_tool_request_middleware=True, skip_tool_execution_middleware=True,
    ))


@pytest.fixture
def process_session(tmp_path, monkeypatch):
    session = ProcessSession("proc_receipt", "echo ready", task_id="sandbox", owner_task_id="sa-receipt")
    monkeypatch.setattr(terminal, "_get_env_config", lambda: {
        "env_type": "local", "cwd": str(tmp_path), "timeout": 30,
        "docker_image": "", "modal_image": "", "daytona_image": "",
    })
    monkeypatch.setattr(terminal, "_check_all_guards", lambda *args, **kwargs: {"approved": True})
    monkeypatch.setattr(terminal, "_acquire_env", lambda *args: SimpleNamespace(env={}))
    monkeypatch.setattr(process_registry, "spawn_local", lambda **kwargs: session)
    return session


def test_explicit_background_receipt_matches_armed_child_policy(process_session, monkeypatch):
    monkeypatch.setattr(type(process_registry), "_config_value", staticmethod(lambda *path: False))
    with delegated_child_context("receipt"):
        result = _dispatch(background=True, notify=True)
    assert result["error"] is None, result
    assert result["notify_on_complete"] is process_session.notify_on_complete is True
    assert result["notification_suppressed"] is True


def test_timeout_promotion_uses_live_child_policy(process_session, monkeypatch):
    for enabled in (True, False):
        monkeypatch.setattr(type(process_registry), "_config_value", staticmethod(lambda *path: enabled))
        with delegated_child_context("receipt"):
            result = _dispatch(timeout=terminal.FOREGROUND_MAX_TIMEOUT + 1)
        assert result["error"] is None, result
        assert should_surface_notification({"owner_task_id": process_session.owner_task_id}) is enabled
        assert result["notify_on_complete"] is process_session.notify_on_complete is True
        assert result["notification_suppressed"] is (not enabled)


def test_foreground_yield_uses_the_adopted_notification_state(process_session, monkeypatch):
    process_session.notify_on_complete = True
    monkeypatch.setattr("gateway.session_context.async_delivery_supported", lambda: False)
    monkeypatch.setattr(process_registry, "adopt_local", lambda *args, **kwargs: process_session)
    env = SimpleNamespace(execute=lambda command, **kw: kw["yield_handler"](None, "partial", ""))
    monkeypatch.setattr(terminal, "_acquire_env", lambda *args: env)
    result = _dispatch()
    assert result["status"] == "yielded_to_background"
    assert result["notify_on_complete"] is process_session.notify_on_complete is False


def test_silent_background_and_child_heartbeat_follow_receipt(process_session, monkeypatch):
    monkeypatch.setattr(process_registry, "arm_heartbeat", lambda session, seconds: seconds)
    assert _dispatch(background=True)["notify_on_complete"] is False
    for enabled in (True, False):
        monkeypatch.setattr(type(process_registry), "_config_value", staticmethod(lambda *path: enabled))
        with delegated_child_context("receipt"):
            result = _dispatch(background=True, notify=True, heartbeat=120)
        assert result["notification_suppressed"] is (not enabled)
        assert ("heartbeat_seconds" in result) is enabled
