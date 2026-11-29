"""A foreground command yielded to the background reports the notification state it really has."""
import json
from types import SimpleNamespace

import pytest


@pytest.mark.parametrize("supported", [False, True])
@pytest.mark.parametrize("surface_child", [False, True])
def test_yield_receipt_matches_the_adopted_session(tmp_path, monkeypatch, supported, surface_child):
    import tools.terminal_tool as terminal
    from agent.delegation_context import delegated_child_context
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
    # Real adoption, so the registry's own stamping of the session decides the receipt.
    proc = SimpleNamespace(pid=4242)
    monkeypatch.setattr(process_registry, "adopt_local", lambda *args, notify_on_complete=True, **kwargs:
                        _session(process_registry, kwargs, notify_on_complete))
    monkeypatch.setattr(terminal, "_acquire_env", lambda *args: SimpleNamespace(
        env={}, execute=lambda command, **kwargs: kwargs["yield_handler"](proc, "partial output")))

    with delegated_child_context("child"):
        result = json.loads(registry.dispatch("terminal", {"command": "sleep 60"}, task_id="sa-child"))

    assert result.get("error") is None, result
    assert result["status"] == "yielded_to_background"
    armed = supported
    assert result["notify_on_complete"] is armed
    assert result.get("notification_suppressed", False) is (armed and not surface_child)
    promised = "You will be notified" in result["note"]
    assert promised is (armed and surface_child)


def _session(process_registry, kwargs, notify_on_complete):
    from tools.process_registry import ProcessSession

    return ProcessSession(id="proc_yield", command=kwargs["command"], task_id=kwargs["task_id"],
                          owner_task_id=kwargs["owner_task_id"], notify_on_complete=notify_on_complete)
