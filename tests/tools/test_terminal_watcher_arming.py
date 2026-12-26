"""Gateway completion watchers are armed at launch, not only after the turn ends.

A ``notify_on_complete`` process that finishes while its launching turn is still running
used to sit in ``pending_watchers`` until the post-turn drain, leaving the chat mute for
the whole turn (#112033).
"""

import json
from types import SimpleNamespace

import pytest

from tools.process_registry import ProcessRegistry
from tools.terminal_tool_background import _register_completion_watcher


def _proc_session():
    return SimpleNamespace(
        id="proc_active", watcher_platform="telegram", watcher_chat_id="123",
        watcher_user_id="u", watcher_user_name="Ada", watcher_thread_id="",
        watcher_message_id="", parent_session_id="",
    )


def _install_runner(monkeypatch, runner):
    import gateway.run as gateway_run
    monkeypatch.setattr(gateway_run, "_gateway_runner_ref", lambda: runner)


def test_live_gateway_arms_watcher_at_registration(monkeypatch):
    armed = []
    _install_runner(monkeypatch, SimpleNamespace(arm_process_watcher=lambda w: armed.append(w) or True))
    registry = ProcessRegistry()

    _register_completion_watcher(registry, _proc_session(), "agent:main:telegram:dm:123")

    assert [w["session_id"] for w in armed] == ["proc_active"]
    assert armed[0]["notify_on_complete"] is True and armed[0]["chat_id"] == "123"
    assert registry.pending_watchers == []


def test_watcher_stays_pending_without_a_serving_gateway(monkeypatch):
    """No runner (CLI-side import) and a runner that is not serving both keep the
    startup / post-turn drain path."""
    registry = ProcessRegistry()
    _install_runner(monkeypatch, None)
    _register_completion_watcher(registry, _proc_session(), "agent:main:telegram:dm:123")

    _install_runner(monkeypatch, SimpleNamespace(arm_process_watcher=lambda w: False))
    _register_completion_watcher(registry, _proc_session(), "agent:main:telegram:dm:123")

    assert [w["session_id"] for w in registry.pending_watchers] == ["proc_active", "proc_active"]


@pytest.mark.parametrize("launch", ["background", "yielded"])
@pytest.mark.parametrize("mode", ["finite", "single_query", "interactive", "finite_remote", "unbound"])
def test_receipt_and_recovered_watcher_match_consumer(monkeypatch, tmp_path, launch, mode):
    from gateway.session_context import clear_session_vars, set_session_vars
    from gateway.session_finite import finite_turn_scope
    from tools import process_registry as processes
    from tools.process_registry_wait_policy import apply_wait_poll_policy
    from tools.terminal_tool import _with_promoted_note
    from tools.terminal_tool_background import spawn_background_process, yield_to_background_handler

    monkeypatch.setenv("HERMES_HOME", str(tmp_path))
    monkeypatch.setenv("HERMES_SINGLE_QUERY_SESSION", "0" if mode == "finite" else "1")
    _install_runner(monkeypatch, None)
    registry = ProcessRegistry()
    monkeypatch.setattr(processes, "process_registry", registry)
    session = processes.ProcessSession(id=f"proc_{launch}_{mode}", command="build", pid=123, host_start_time=1,
                                       task_id="parent", session_key="route")
    registry._running[session.id] = session
    registry._write_checkpoint()  # The initial snapshot taken by both spawn and adoption.
    monkeypatch.setattr(registry, "spawn_local", lambda **kwargs: session)
    monkeypatch.setattr(registry, "adopt_local", lambda *args, **kwargs: session)
    args = dict(command="build", env_type="local", cwd=str(tmp_path), effective_task_id="parent",
                task_id="parent", session_key="route")
    finite = {"interactive": False, "single_query": None}.get(mode, True)
    tokens = set_session_vars(platform="telegram" if mode == "finite_remote" else "local", chat_id="123",
                              session_id="owner", session_key="" if mode == "unbound" else "route")
    try:
        with finite_turn_scope(finite):
            if launch == "background":
                receipt = json.loads(spawn_background_process(
                    **args, env=SimpleNamespace(env={}), workdir=None, effective_pty=False,
                    notify_on_complete=True, watch_patterns=None, approval_note=None, pty_disabled_reason=None,
                    heartbeat_seconds=60 if mode == "finite" else 0))
            else:
                receipt = yield_to_background_handler(**args)(object(), "partial")["notification_receipt"]
            armed = mode in ("interactive", "finite")
            assert receipt["notify_on_complete"] is session.notify_on_complete is armed
            if not armed:
                assert "wait" in receipt["notify_unsupported"]
            if mode == "finite":
                assert "session note without starting a new turn" in receipt["completion_delivery"]
                assert "wait or poll" in receipt["completion_delivery"]
                if launch == "background":
                    assert "heartbeat_ignored" in receipt and not session.heartbeat_seconds
                    promoted = json.loads(_with_promoted_note(json.dumps(receipt), 601))
                    assert "arrives as a notification" not in promoted["promoted_from_foreground"]
            result = apply_wait_poll_policy("wait", session.id, {"status": "timeout", "timeout_note": "Running."})
            assert ("You will be notified" in result["timeout_note"]) is (mode == "interactive")
            if mode == "finite":
                assert "Wait again" in result["timeout_note"]
                assert "note" not in apply_wait_poll_policy("poll", session.id, {"status": "running"})
    finally:
        clear_session_vars(tokens)

    recovered = ProcessRegistry()
    monkeypatch.setattr(recovered, "_detached_host_fate", lambda pid, start: "running")
    assert recovered.recover_from_checkpoint() == 1
    assert recovered._running[session.id].notify_on_complete is armed
    assert recovered.pending_watchers == registry.pending_watchers
    assert [w["chat_id"] for w in recovered.pending_watchers] == (["123"] if armed else [])
