"""Tests for AIAgent._summarize_background_review_actions.

Regression coverage for issue #14944: the background memory/skill review used
to re-surface tool results that were already present in the conversation
history before the review started (e.g. an earlier "Cron job '...' created.").
"""

import json

from run_agent import AIAgent

_summarize = AIAgent._summarize_background_review_actions

def _tool_msg(tool_call_id, payload):
    return {
        "role": "tool",
        "tool_call_id": tool_call_id,
        "content": json.dumps(payload),
    }

def test_skips_prior_tool_messages_by_tool_call_id():
    """Stale 'created' tool result from prior history must not be re-surfaced."""
    prior_payload = {"success": True, "message": "Cron job 'remind-me' created."}
    new_payload = {
        "success": True,
        "message": "Entry added",
        "target": "user",
    }

    snapshot = [
        {"role": "user", "content": "create a reminder"},
        _tool_msg("call_old", prior_payload),
        {"role": "assistant", "content": "done"},
    ]
    review_messages = list(snapshot) + [
        {"role": "user", "content": "<review prompt>"},
        _tool_msg("call_new", new_payload),
    ]

    actions = _summarize(review_messages, snapshot)

    assert "Cron job 'remind-me' created." not in actions
    assert "User profile updated" in actions

def test_includes_genuinely_new_actions():
    new_payload = {
        "success": True,
        "message": "Memory entry created.",
    }
    review_messages = [_tool_msg("call_new", new_payload)]

    actions = _summarize(review_messages, prior_snapshot=[])

    assert actions == ["Memory entry created."]

def test_falls_back_to_content_equality_when_tool_call_id_missing():
    """If a tool message has no tool_call_id, match prior entries by content."""
    payload = {"success": True, "message": "Cron job 'X' created."}
    raw = json.dumps(payload)
    prior_msg = {"role": "tool", "content": raw}  # no tool_call_id
    review_messages = [
        {"role": "tool", "content": raw},  # same content -> stale, skip
        _tool_msg("call_new", {"success": True, "message": "Skill created."}),
    ]

    actions = _summarize(review_messages, [prior_msg])

    assert "Cron job 'X' created." not in actions
    assert "Skill created." in actions

def test_handles_non_json_tool_content_gracefully():
    review_messages = [
        {"role": "tool", "tool_call_id": "x", "content": "not-json"},
        _tool_msg("call_y", {"success": True, "message": "Memory updated."}),
    ]

    actions = _summarize(review_messages, [])

    assert actions == ["Memory updated."]

def test_empty_inputs():
    assert _summarize([], []) == []
    assert _summarize(None, None) == []


def _review_transcript(tool_name, args, raw):
    return [
        {"role": "assistant", "tool_calls": [
            {"id": "c1", "function": {"name": tool_name, "arguments": json.dumps(args)}}]},
        {"role": "tool", "tool_call_id": "c1", "content": raw},
    ]


def _background_call(fn, **kwargs):
    from tools.skill_provenance import reset_current_write_origin, set_current_write_origin

    token = set_current_write_origin("background_review")
    try:
        return fn(**kwargs)
    finally:
        reset_current_write_origin(token)


def _enable_write_approval(subsystem):
    from hermes_constants import get_hermes_home

    (get_hermes_home() / "config.yaml").write_text(f"{subsystem}:\n  write_approval: true\n", encoding="utf-8")


def _pending_files(subsystem):
    from hermes_constants import get_hermes_home

    return list((get_hermes_home() / "pending" / subsystem).glob("*.json"))


def test_gated_memory_save_surfaces_pending_command(tmp_path, monkeypatch):
    """A background-review memory write the approval gate staged is the user's only chance to
    approve it: the review fork's own summary is never published, so the summary must say so."""
    from tools.memory_tool import memory_tool
    from tools.memory_tool_store import MemoryStore

    _enable_write_approval("memory")
    monkeypatch.setattr("tools.memory_tool.get_memory_dir", lambda: tmp_path)
    store = MemoryStore(memory_char_limit=2000, user_char_limit=1000)
    store.load_from_disk()
    args = {"action": "add", "target": "user", "content": "prefers terse replies"}

    raw = _background_call(memory_tool, store=store, **args)

    assert json.loads(raw)["staged"] is True
    assert len(_pending_files("memory")) == 1
    assert "prefers terse replies" not in store._entries_for("user")  # the gate still holds
    transcript = _review_transcript("memory", args, raw)
    for mode in ("on", "verbose"):
        actions = _summarize(transcript, [], notification_mode=mode)
        assert len(actions) == 1 and "/memory pending" in actions[0]


def test_gated_skill_save_surfaces_pending_command():
    from hermes_constants import get_hermes_home
    from tools.skill_manager_tool import skill_manage

    _enable_write_approval("skills")
    content = "---\nname: terse-replies\ndescription: Reply tersely when asked.\n---\n\n# Terse replies\n"
    args = {"action": "create", "name": "terse-replies", "content": content}

    raw = _background_call(skill_manage, **args)

    assert json.loads(raw)["staged"] is True
    assert len(_pending_files("skills")) == 1
    assert not list((get_hermes_home() / "skills").rglob("terse-replies"))  # the gate still holds
    transcript = _review_transcript("skill_manage", args, raw)
    for mode in ("on", "verbose"):
        actions = _summarize(transcript, [], notification_mode=mode)
        assert len(actions) == 1 and "/skills pending" in actions[0]
