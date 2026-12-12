"""A foreground command yielded to the background reports the notification state it really has."""
import json
import os
from types import SimpleNamespace

import pytest


@pytest.mark.parametrize("supported,hosted", [(False, False), (True, False), (True, True)])
@pytest.mark.parametrize("surface_child", [False, True])
def test_yield_receipt_matches_the_adopted_session(tmp_path, monkeypatch, supported, hosted, surface_child):
    import tools.terminal_tool as terminal
    from tools.process_registry import process_registry
    from tools.registry import registry

    monkeypatch.setattr(terminal, "_get_env_config", lambda: {
        "env_type": "local", "cwd": str(tmp_path), "timeout": 30,
        "docker_image": "", "singularity_image": "", "modal_image": "", "daytona_image": "",
    })
    monkeypatch.setattr(terminal, "_check_all_guards", lambda *args, **kwargs: {"approved": True})
    monkeypatch.setattr(type(process_registry), "_surface_child_process_notifications",
                        staticmethod(lambda: surface_child))
    monkeypatch.setattr("gateway.session_context.async_delivery_supported", lambda: supported)
    scope = SimpleNamespace(tenant="tenant", agent="agent") if hosted else None
    monkeypatch.setattr("tools.environments.sandbox_scope.hosted_scope", lambda: scope)
    proc = SimpleNamespace(pid=os.getpid())
    armed_at_start = []
    monkeypatch.setattr(process_registry, "_track_started",
                        lambda session, *_: armed_at_start.append(session.notify_on_complete))
    monkeypatch.setattr(terminal, "_acquire_env", lambda *args: SimpleNamespace(
        env={}, execute=lambda command, **kwargs: kwargs["yield_handler"](proc, "partial output")))

    # Notification consumers use the owner even without an in-process child context.
    result = json.loads(registry.dispatch("terminal", {"command": "sleep 60"}, task_id="sa-child"))

    assert result.get("error") is None, result
    assert result["status"] == "yielded_to_background"
    armed = supported and not hosted
    assert armed_at_start == [armed]
    assert result["notify_on_complete"] is armed
    assert result.get("notification_suppressed", False) is (armed and not surface_child)
    promised = "You will be notified" in result["note"]
    assert promised is (armed and surface_child)
