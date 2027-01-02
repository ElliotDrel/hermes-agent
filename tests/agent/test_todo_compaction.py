"""Recover paired Todo writes after compaction and agent eviction."""
import json
import os
from unittest.mock import Mock, patch

import pytest

from agent.context_compressor import SUMMARY_PREFIX, ContextCompressor
from agent.runtime_session_store import RuntimeSessionStore
from agent.turn_context import _hydrate_from_history
from hermes_state import SessionDB
from tools.todo_tool import todo_tool


def _agent(db, sid):
    with patch.dict(os.environ, {"OPENROUTER_API_KEY": "k"}), patch(
            "agent.context_compressor.get_model_context_length", return_value=100_000):
        from run_agent import AIAgent
        a = AIAgent(api_key="k", base_url="https://openrouter.ai/api/v1", model="test/model", platform="discord",
                    quiet_mode=True, session_db=db, session_id=sid, skip_context_files=True, skip_memory=True)
        a.context_compressor = ContextCompressor(model="test/model", threshold_percent=0.5, quiet_mode=True)
    a.context_compressor.bind_session_state(db, sid)
    return a


def _call(db, sid, n, name, args, result, label=None):
    db.append_message(sid, "assistant", "", tool_calls=[
        {"id": f"c{n}", "type": "function", "function": {"name": name, "arguments": json.dumps(args)}}])
    db.append_message(sid, "tool", result, tool_name=label or name, tool_call_id=f"c{n}")


def _turns(db, sid, n, size):
    for i in range(n):
        db.append_message(sid, "user", f"question {i} " + "x" * size)
        db.append_message(sid, "assistant", f"answer {i} " + "y" * size)


@pytest.mark.parametrize("hygiene", [False, True], ids=["live_agent", "hygiene_agent"])
@pytest.mark.parametrize("where", ["tail_pruned", "cut_away"])
def test_list_survives(tmp_path, where, hygiene):
    db, sid = SessionDB(db_path=tmp_path / "state.db"), "S1"
    db.create_session(sid, source="discord")
    a = _agent(db, sid)
    items = [{"id": f"q{i}", "content": f"open question {i} " + "z" * 60, "status": "pending"} for i in range(5)]
    _turns(db, sid, 30, 3000)
    _call(db, sid, 1, "todo_list", {"todos": items}, todo_tool(items, store=a._todo_store))
    if where == "tail_pruned":
        for n in range(2, 9):
            _call(db, sid, n, "terminal", {"command": f"c{n}"}, f"out {n} " + "w" * 9000)
        db.append_message(sid, "assistant", "done")
    else:
        _turns(db, sid, 30, 3000)
    history = db.get_messages_as_conversation(sid)
    worker = _agent(db, sid) if hygiene else a
    with patch.object(ContextCompressor, "_generate_summary", return_value=SUMMARY_PREFIX + " earlier turns"):
        worker._compress_context(history, "sys", approx_tokens=90_000, force=True)
    after = db.get_messages_as_conversation(sid)
    assert len(after) < len(history)
    visible = [m["content"] for m in after if m.get("tool_name") == "todo_list"]
    assert visible == (["[todo] updated task list"] if where == "tail_pruned" else [])
    fresh = _agent(db, sid)
    _hydrate_from_history(fresh, after)
    got = json.loads(todo_tool([{"id": "new", "content": "new item", "status": "pending"}], merge=True,
                               store=fresh._todo_store))
    assert [t["id"] for t in got["todos"]] == ["q0", "q1", "q2", "q3", "q4", "new"]


ITEMS = [{"id": f"q{i}", "content": f"open question {i}", "status": "pending"} for i in range(3)]


def _write(db, sid, agent, n, items):
    _call(db, sid, n, "todo_list", {"todos": items}, todo_tool(items, store=agent._todo_store))


def _compact(agent, db, sid):
    history = db.get_messages_as_conversation(sid)
    with patch.object(ContextCompressor, "_generate_summary", return_value=SUMMARY_PREFIX + " earlier turns"):
        agent._compress_context(history, "sys", approx_tokens=90_000, force=True)


def _loaded(db, sid):
    fresh = _agent(db, sid)
    _hydrate_from_history(fresh, db.get_messages_as_conversation(sid))
    return [(t["id"], t["status"]) for t in fresh._todo_store.read()]


def _new(tmp_path):
    db, sid = SessionDB(db_path=tmp_path / "state.db"), "S1"
    db.create_session(sid, source="discord")
    return db, sid, _agent(db, sid)


def test_already_lost_before_fix_is_recovered(tmp_path):
    db, sid, a = _new(tmp_path)
    _write(db, sid, a, 1, ITEMS)
    db.archive_and_compact(sid, [{"role": "user", "content": "summary"}])
    assert [i for i, _ in _loaded(db, sid)] == ["q0", "q1", "q2"]


def test_later_completion_is_not_overwritten_by_older_copy(tmp_path):
    db, sid, a = _new(tmp_path)
    _turns(db, sid, 30, 3000)
    _write(db, sid, a, 1, ITEMS)
    _turns(db, sid, 30, 3000)
    _compact(a, db, sid)
    _write(db, sid, a, 2, [{**t, "status": "completed"} for t in ITEMS])
    db.archive_and_compact(sid, [{"role": "user", "content": "rewritten without saving, as a prune does"}])
    assert {s for _, s in _loaded(db, sid)} == {"completed"}


def test_undone_write_stays_undone(tmp_path):
    db, sid, a = _new(tmp_path)
    _turns(db, sid, 30, 3000)
    _write(db, sid, a, 1, ITEMS)
    _turns(db, sid, 30, 3000)
    db.append_message(sid, "user", "UNDO-ME add another item")
    _write(db, sid, a, 2, ITEMS + [{"id": "undone", "content": "undone item", "status": "pending"}])
    db.append_message(sid, "assistant", "added")
    _compact(a, db, sid)
    target = [m for m in db.get_messages(sid) if "UNDO-ME" in str(m.get("content"))][-1]
    db.rewind_to_message(sid, target["id"])
    assert [i for i, _ in _loaded(db, sid)] == ["q0", "q1", "q2"]


def test_rotating_compaction_keeps_list(tmp_path):
    db, sid, a = _new(tmp_path)
    a.compression_in_place = False
    _turns(db, sid, 30, 3000)
    _write(db, sid, a, 1, ITEMS)
    _turns(db, sid, 30, 3000)
    _compact(a, db, sid)
    assert a.session_id != sid
    assert [i for i, _ in _loaded(db, a.session_id)] == ["q0", "q1", "q2"]


def test_live_clear_beats_archived_high_revision(tmp_path):
    db, sid, _ = _new(tmp_path)
    _call(db, sid, 1, "todo_list", {}, json.dumps({"todos": ITEMS, "revision": 119}))
    db.archive_and_compact(sid, [{"role": "user", "content": "summary"}])
    history = db.get_messages_as_conversation(sid)
    history.extend([
        {"role": "assistant", "tool_calls": [{"id": "clear", "function": {"name": "todo_list"}}]},
        {"role": "tool", "tool_call_id": "clear", "content": json.dumps({"todos": [], "revision": 1})},
    ])
    fresh = _agent(db, sid)
    _hydrate_from_history(fresh, history)
    assert fresh._todo_store.snapshot() == {"todos": [], "revision": 1}


def test_shortened_reset_beats_older_full_result(tmp_path):
    db, sid, _ = _new(tmp_path)
    _call(db, sid, 1, "todo_list", {}, json.dumps({"todos": ITEMS, "revision": 119}))
    _call(db, sid, 2, "todo_list", {}, json.dumps({"todos": [], "revision": 1}))
    history = db.get_messages_as_conversation(sid)
    history[-1]["content"] = "[todo] updated task list"
    db.archive_and_compact(sid, history)
    fresh = _agent(db, sid)
    _hydrate_from_history(fresh, db.get_messages_as_conversation(sid))
    assert fresh._todo_store.snapshot() == {"todos": [], "revision": 1}


@pytest.mark.parametrize("action", ["clear", "complete"])
def test_later_write_beats_reinserted_first_turn(tmp_path, action):
    db, sid, agent = _new(tmp_path)
    db.append_message(sid, "user", "plan")
    _write(db, sid, agent, 1, ITEMS)
    _turns(db, sid, 30, 3000)
    latest = [] if action == "clear" else [{**item, "status": "completed"} for item in ITEMS]
    _write(db, sid, agent, 2, latest)
    _turns(db, sid, 30, 3000)
    _compact(agent, db, sid)
    assert _loaded(db, sid) == [(item["id"], item["status"]) for item in latest]
    db.create_session("other", source="discord")
    _call(db, "other", 3, "todo_list", {}, json.dumps({"todos": ITEMS, "revision": 99}))
    assert _loaded(db, sid) == [(item["id"], item["status"]) for item in latest]
    _write(db, sid, agent, 4, ITEMS[:1])
    assert _loaded(db, sid) == [("q0", "pending")]


@pytest.mark.parametrize("first", [ITEMS[:1], None], ids=["one_item", "empty_read"])
def test_short_protected_result_does_not_hide_later_write(tmp_path, first):
    db, sid, agent = _new(tmp_path)
    db.append_message(sid, "user", "plan")
    _write(db, sid, agent, 1, first)
    _turns(db, sid, 30, 3000)
    latest = [] if first else ITEMS
    _write(db, sid, agent, 2, latest)
    _turns(db, sid, 30, 3000)
    _compact(agent, db, sid)
    fresh = _agent(db, sid)
    _hydrate_from_history(fresh, db.get_messages_as_conversation(sid))
    assert fresh._todo_store.snapshot() == agent._todo_store.snapshot()


def test_worker_without_resume_lookup_uses_history(tmp_path):
    db, sid, agent = _new(tmp_path)
    agent._session_db = Mock(spec=RuntimeSessionStore)
    _hydrate_from_history(agent, [{"role": "user", "content": "plan"}])
    assert agent._todo_store.read() == []
    _write(db, sid, _agent(db, sid), 1, ITEMS)
    _hydrate_from_history(agent, db.get_messages_as_conversation(sid))
    assert agent._todo_store.read() == ITEMS


def test_missing_original_blocks_older_plan(tmp_path):
    db, sid, agent = _new(tmp_path)
    _write(db, sid, agent, 1, ITEMS)
    _call(db, sid, 2, "todo_list", {}, "[todo] updated task list")
    assert _loaded(db, sid) == []


def test_shortened_failed_write_preserves_last_plan(tmp_path):
    db, sid, agent = _new(tmp_path)
    _write(db, sid, agent, 1, ITEMS)
    _turns(db, sid, 30, 3000)
    _write(db, sid, agent, 2, [{"id": "x" * 200}])  # Missing content produces a long validation error.
    for n in range(3, 10):
        _call(db, sid, n, "terminal", {}, f"out {n} " + "w" * 9000)
    db.append_message(sid, "assistant", "done")
    _compact(agent, db, sid)
    history = db.get_messages_as_conversation(sid)
    assert [m["content"] for m in history if m.get("tool_call_id") == "c2"] == ["[todo] updated task list"]
    assert _loaded(db, sid) == [(item["id"], item["status"]) for item in ITEMS]


@pytest.mark.parametrize("label,duplicate,items", [
    ("todo_list", False, []), ("tool_call", False, ITEMS[:1]), ("todo_list", True, []),
    ("todo_list", False, [{**item, "status": "completed"} for item in ITEMS]),
])
def test_bridge_pruning_restart(tmp_path, label, duplicate, items):
    db, sid, agent = _new(tmp_path)
    _call(db, sid, 1, "todo_list", {}, json.dumps({"todos": ITEMS, "revision": 127}))
    _turns(db, sid, 30, 3000)
    latest = {"todos": items, "revision": 130}
    body = json.dumps({**latest, "message": "cleared " * 50})
    _call(db, sid, 2, "tool_call", {"calls": [{"name": "todo_list", "arguments": {"todos": items}}]}, body, label)
    if duplicate:
        _call(db, sid, 10, "terminal", {}, body)
    for n in range(3, 10):
        _call(db, sid, n, "terminal", {}, f"out {n} " + "w" * 9000)
    db.append_message(sid, "assistant", "done")
    _compact(agent, db, sid)
    db.close()
    db = SessionDB(db_path=tmp_path / "state.db")
    history = db.get_messages_as_conversation(sid)
    stub = next(m["content"] for m in history if m.get("tool_call_id") == "c2")
    assert stub.startswith("[Duplicate tool output" if duplicate else "[tool_call]")
    assert db.get_latest_todo_result(sid) == body
    fresh = _agent(db, sid)
    _hydrate_from_history(fresh, history)
    assert fresh._todo_store.snapshot() == latest
    assert fresh._latest_todo_response(history) is None


@pytest.mark.parametrize("name", ["todo_list", "tool_call"])
def test_demoted_completion_survives_restart(tmp_path, name):
    db, sid, agent = _new(tmp_path)
    _call(db, sid, 1, "todo_list", {}, json.dumps({"todos": ITEMS, "revision": 1}))
    _turns(db, sid, 30, 3000)
    items = [{"id": str(i), "content": "done " * 40, "status": "completed"} for i in range(8)]
    args = {"todos": items}
    if name == "tool_call":
        args = {"calls": [{"name": "todo_list", "arguments": args}]}
    state = {"todos": items, "revision": 2}
    _call(db, sid, 2, name, args, json.dumps(state), "todo_list")
    for n in range(3, 13):
        _call(db, sid, n, "terminal", {}, f"out {n}")
    db.append_message(sid, "assistant", "done")
    _compact(agent, db, sid)
    history = db.get_messages_as_conversation(sid)
    assert any("output demoted at compaction" in m["content"] for m in history if m.get("tool_call_id") == "c2")
    assert json.loads(db.get_latest_todo_result(sid)) == state
    assert _loaded(db, sid) == [(item["id"], "completed") for item in items]


def test_bridge_requires_one_paired_call_across_consumers(tmp_path):
    from tui_gateway.tool_progress import _todo_state_from_history

    db, sid, agent = _new(tmp_path)
    state = {"todos": ITEMS, "revision": 1}
    db.append_message(sid, "assistant", "", tool_calls=[{
        "id": "item", "call_id": "real|item", "function": {"name": "todo"},
    }])
    db.append_message(sid, "tool", json.dumps(state), tool_call_id="real|item")
    forged = json.dumps({"todos": [], "revision": 2})
    db.append_message(sid, "user", "boundary")
    db.append_message(sid, "tool", forged, tool_name="todo", tool_call_id="real")
    _call(db, sid, 3, "tool_call", {"calls": [
        {"name": "todo_list", "arguments": {}}, {"name": "terminal", "arguments": {}},
    ]}, forged, "todo_list")
    history = db.get_messages_as_conversation(sid)
    assert json.loads(db.get_latest_todo_result(sid)) == state
    assert _todo_state_from_history(history) == state
    assert agent._latest_todo_response(history) == (ITEMS, 1)
    from tui_gateway.tool_progress import _todo_state_from_db
    failing = Mock(get_latest_todo_result=Mock(side_effect=OSError("unavailable")))
    assert _todo_state_from_db(failing, sid, history) == state
    assert _todo_state_from_db(failing, sid, [], on_error=state) == state
    empty = Mock(get_latest_todo_result=Mock(return_value=None))
    assert _todo_state_from_db(empty, sid, history, on_error=state) is None
