"""Contracts at the production and network boundaries. Synthetic inputs only."""

import asyncio
import json
import sqlite3
import sys
from contextlib import closing
from types import SimpleNamespace

import pytest

from evals.food_log import snapshot
from evals.food_log.history import analyze, receipts
from evals.food_log.metrics import sent_ms
from evals.food_log.scenario import FOOD, Case, Write, standard


def test_history_deduplicates_copies_but_not_retries(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(snapshot, "RESULTS", tmp_path / "results")
    path = tmp_path / "state.db"
    mid = 1450000000000000000
    stamp = sent_ms(mid) / 1000
    with closing(sqlite3.connect(path)) as db:
        db.executescript("""
            PRAGMA journal_mode=WAL;
            CREATE TABLE sessions(id, parent_session_id, started_at, source, chat_id, runtime_revision,
              system_prompt, system_prompt_hash, input_tokens, cache_read_tokens, cache_write_tokens,
              output_tokens, estimated_cost_usd, actual_cost_usd, api_call_count);
            CREATE TABLE session_model_usage AS SELECT *, id session_id, '' task FROM sessions;
            CREATE TABLE system_prompts(hash, prompt);
            CREATE TABLE messages(id INTEGER PRIMARY KEY, session_id, role, platform_message_id,
              timestamp, tool_calls, tool_call_id, display_kind, _compressed_summary, content, api_content, tool_name);
        """)
        db.execute("INSERT INTO sessions VALUES(1,NULL,?,'discord','42',3,?,NULL,10,90,0,8,1,NULL,2)",
                   (stamp, "Conversation started: Monday, January 01, 2001"))
        db.execute("INSERT INTO session_model_usage SELECT *, id, 'vision' FROM sessions")
        db.execute("INSERT INTO session_model_usage SELECT *, id, '' FROM sessions")

        def add(role, text="", identity=None, offset=0, calls=None, tool=None, name=None, summary=0):
            db.execute("INSERT INTO messages VALUES(NULL,1,?,?,?,?,?,NULL,?,?,NULL,?)",
                       (role, identity, stamp + offset, calls, tool, summary, text, name))

        fn = {"name": FOOD, "arguments": {"name": "private-marker", "serving_grams": 40}}
        wrapped = {"name": "tool_call", "arguments": json.dumps({"calls": [fn]})}
        for cid in ("original", "original", "retry"):
            wrapped["arguments"] = json.dumps({"calls": [{**fn, "arguments": {**fn["arguments"], "operation_id": cid}}]})
            add("user", "private-marker", str(mid))
            add("assistant", calls=json.dumps([{"id": cid, "function": wrapped}]))
            add("tool", json.dumps({"success": True, "replayed": cid == "retry"}), tool=cid, name=FOOD)
        add("assistant", "done", offset=125)
        add("user", summary=1)
        add("user", "Log private-marker", str(mid + (86400000 << 22)), offset=86400)
        add("assistant", calls=json.dumps([{"id": "vision", "function": {"name": "vision_analyze"}}]))
        db.execute("UPDATE messages SET api_content='image_url' WHERE id=12")
        db.execute("INSERT INTO sessions SELECT 2,1,started_at+5,source,chat_id,runtime_revision,"
                   "system_prompt,system_prompt_hash,0,0,0,0,0,NULL,0 FROM sessions WHERE id=1")
        db.execute("INSERT INTO messages SELECT NULL,2,role,platform_message_id,timestamp,tool_calls,"
                   "tool_call_id,display_kind,_compressed_summary,content,api_content,tool_name FROM messages")
        db.execute("UPDATE messages SET tool_name='tool_call' WHERE role='tool'")
        db.commit()
        (tmp_path / "gateway.log").write_text(
            f"[Discord] receipt ack eyes on {mid} landed 45 ms after send\n", encoding="utf-8")
        with snapshot.snapshot(path) as copy:
            report, cases = analyze(copy, "42", receipts(tmp_path))
            with pytest.raises(sqlite3.OperationalError):
                copy.execute("DELETE FROM messages")
            assert db.execute("SELECT count(*) FROM messages").fetchone()[0] == 26
    assert not snapshot.RESULTS.exists() or not list(snapshot.RESULTS.iterdir())
    assert "private-marker" not in json.dumps(report) + capsys.readouterr().out
    total = report["all"]
    assert total["turns"] == 2 and total["ack_ms"]["median"] == 45
    assert total["foods"] == total["repeated_write_attempts"] == total["compactions"] == 1
    assert total["per_turn"]["usd"] == 1 and total["cache_hit_ratio"] == .9
    assert total["per_turn"]["by_tool"] == {FOOD: 1, "vision_analyze": .5}
    assert sum(d["usd"] for d in report["by_day"].values()) == 2
    assert all(n == 1 for n in report["candidates"].values())
    assert len(cases) == 2 and Case.parse(cases[0]).steps[0].expected[0].args == fn["arguments"]


def test_delivery_and_score_require_real_receipts():
    pytest.importorskip("discord")
    from evals.food_log.driver import Event, observe
    from evals.food_log.grade import exactly_once, score
    from evals.food_log.launch import admitted

    mid = 1450000000000000000
    start = sent_ms(mid)
    events = [Event(start + 1, 0, mid - 1, reaction=True),
              Event(start + 20, 0, mid, reaction=True), Event(start + 80, 2, mid, "Working")]
    assert observe([mid], events, ["done"]) == ([20], 0)
    assert observe([mid], events + [Event(start + 80, 2, mid, "done")], ["done"]) == ([20], 1)
    message = SimpleNamespace(author=SimpleNamespace(bot=True, id=1), channel=SimpleNamespace(id=2),
                              guild=True, webhook_id=None)
    assert admitted(message, "1", "2")
    assert not admitted(message, "3", "2") and not admitted(message, "1", "3")
    write = Write("log_food", {"name": "A"})
    item = {"tool": "log_food", "args": {"name": "A", "date": "2026-01-01"}}
    assert exactly_once([write], [item])
    assert not exactly_once([write], [item, item]) and not exactly_once([write], [])
    assert not exactly_once([write], [{**item, "args": {"name": "B"}}])
    stats = dict(turns=1, ack_ms={"n": 1, "median": 50}, writes_exact=True, replies=1, persisted=1,
                 date_correct=True, compression_ok=True, per_turn=dict(input_tokens=100, cache_write_tokens=0,
                 output_tokens=50, calls=1), meter_usd=.05, writes=1, cache_hit_ratio=.7)
    assert score(stats)["score"] > 80 > score({**stats, "writes_exact": False})["score"]
    assert not score({**stats, "writes": 0})["correct"]
    assert len(Case.parse(standard().json()).steps) == 6


def test_budget_blocks_calls_before_forwarding():
    pytest.importorskip("aiohttp")
    from aiohttp import web
    from evals.food_log.budget import Budget, reported_tokens

    for value in (float("inf"), float("nan"), 0):
        with pytest.raises(ValueError):
            Budget(1, value, 1, 1000)
    budget = Budget(1, .0011, 1, 1000)
    budget.check(1)
    with pytest.raises(RuntimeError):
        budget.check(1)
    budget.hold()
    budget.settle(reported_tokens(b'data: {"usage":{"total_tokens":200}}\n\ndata: [DONE]', True))
    with pytest.raises(web.HTTPPaymentRequired):
        budget.hold()
    with pytest.raises(RuntimeError):
        budget.check()


def test_both_ledgers_round_trip_over_stdio(tmp_path):
    pytest.importorskip("mcp")
    from mcp import ClientSession, StdioServerParameters
    from mcp.client.stdio import stdio_client
    from evals.food_log.sandbox import HERE

    async def test_write(server, tool, payload):
        log = tmp_path / server
        params = StdioServerParameters(command=sys.executable, args=[str(HERE / "ledger.py"), server, str(log)])
        async with stdio_client(params) as streams, ClientSession(*streams) as client:
            await client.initialize()
            assert tool in {t.name for t in (await client.list_tools()).tools}
            assert (await client.call_tool(tool, {})).is_error
            assert (await client.call_tool(tool, {**payload, "unknown": 1})).is_error
            assert not (await client.call_tool(tool, payload)).is_error
            assert json.loads(log.read_text()) == {"tool": tool, "args": payload}

    asyncio.run(test_write("carb-manager", "log_food", {
        "name": "A", "operation_id": "test_001", "meal": "lunch", "date": "2026-01-01"}))
    asyncio.run(test_write("whoop-journal", "whoop_log_journal", {
        "date": "2026-01-01", "entries": [{"behavior": 1,
            "expected": {"answered_yes": None, "magnitude": None, "time": None},
            "changes": {"answered_yes": False}}]}))


def test_live_summary_never_hides_a_failed_repeat():
    from evals.food_log.grade import comparison

    row = {"ref": "a", "case": 0, "correct": True, "score": 90, "input_tokens": 100, "cache_read_tokens": 250,
           "output_tokens": 50, "cache_hit_ratio": .7, "usd": None, "meter_usd": .02, "median_ack_ms": 120,
           "replies": 1, "writes": 1, "calls": 1}
    runs = [dict(row, repeat=i) for i in range(3)]
    planned = {("a", 0, i) for i in range(3)}
    with pytest.raises(ValueError):
        comparison(runs[:2], planned)
    with pytest.raises(ValueError):
        comparison([runs[0], runs[1], runs[1]], planned)
    runs[2].update(score=64, correct=False)
    summary = comparison(runs, planned)
    assert summary["scores"]["a"] == 64
    assert summary["summary"][0]["median_ack_ms"]["median"] == 120


def test_proxy_accounts_auxiliary_requests_and_refuses_overcommit():
    pytest.importorskip("aiohttp")
    from aiohttp import ClientSession
    from evals.food_log.budget import Budget, metered
    from tests.fakes.fake_llm_provider import FakeLLMServer, Text

    async def check():
        budget = Budget(2, .010001, 1, 10000)
        with FakeLLMServer(lambda _: Text("Done")) as provider:
            async with metered(budget, "fake-model", provider.base_url, "fixture") as (url, key):
                async with ClientSession() as client:
                    async def request():
                        async with client.post(url + "/chat/completions",
                                               headers={"Authorization": "Bearer " + key},
                                               json={"messages": [{"role": "user", "content": "test"}],
                                                     "stream": True}) as response:
                            return response.status

                    assert await request() == 200
                    assert 0 < budget.spent < budget.limit
                    assert await request() == 402
                    assert budget.aborted

    asyncio.run(check())


def test_invalid_usage_keeps_reservation_and_stops_spending():
    pytest.importorskip("aiohttp")
    from aiohttp import web
    from evals.food_log.budget import Budget

    budget = Budget(2, .01, 1, 1000)
    budget.hold()
    with pytest.raises(web.HTTPBadGateway):
        budget.settle(True)
    assert budget.aborted and budget.reserved == budget.reserve


def test_reject_incomplete_and_misspelled_scenarios():
    for field in ("photo", "queue", "action"):
        with pytest.raises(ValueError):
            Case.parse({"kinds": [], "steps": [{"text": "a", "expected": [], field: "x"}]})
    with pytest.raises(ValueError):
        Case.parse({"kinds": [], "steps": [{"text": "a", "expected": []}]})


def test_text_is_not_an_ack_or_proof_of_partial_delivery():
    pytest.importorskip("discord")
    from evals.food_log.driver import Event, observe

    mid = 1450000000000000000
    start = sent_ms(mid)
    progress = Event(start + 1, 2, mid, "Working")
    assert observe([mid], [progress], ["Working"]) == ([], 0)
    prefix = "A" * 60
    assert observe([mid], [Event(start + 2, 3, mid, prefix)], [prefix + "B"]) == ([], 0)
    assert observe([mid], [Event(start + 2, 3, mid, "Done")], ["Done"]) == ([], 1)


def test_auxiliary_missing_estimate_is_not_free():
    from evals.food_log.metrics import usage, rates
    from collections import Counter

    with closing(sqlite3.connect(":memory:")) as db:
        db.row_factory = sqlite3.Row
        db.executescript("""
            CREATE TABLE session_model_usage(session_id, task, api_call_count, estimated_cost_usd,
                actual_cost_usd, input_tokens, cache_read_tokens, cache_write_tokens, output_tokens);
            INSERT INTO session_model_usage VALUES(1, 'vision', 1, 0, 0, 10, 3, 1, 4);
        """)
        session = dict(id=1, api_call_count=1, estimated_cost_usd=1, input_tokens=1,
                       cache_read_tokens=1, cache_write_tokens=1, output_tokens=1)
        report = rates(usage(db, session), Counter(), 1)
    assert report["known_usd"] == 1 and report["usd"] is report["per_turn"]["usd"] is None
    assert report["cache_hit_ratio"] == 4 / 15


def test_receipts_match_expanded_positions():
    from evals.food_log.history import receipt_positions

    results = [{"result": {"success": True, "replayed": True}}, {"result": {"success": True}}]
    assert receipt_positions(json.dumps({"results": results})) == {1}
    assert receipt_positions(r'prefix {\"success\":true}') == {0}
    assert not receipt_positions(r'prefix {\"success\":true,\"replayed\":true}')
    assert not receipt_positions(json.dumps({"error": "success: true"}))


def test_journal_requires_timezone_and_bounded_changes():
    jsonschema = pytest.importorskip("jsonschema")
    from evals.food_log.sandbox import HERE

    schemas = json.loads((HERE / "schemas.json").read_text(encoding="utf-8"))
    validator = jsonschema.Draft7Validator(schemas["whoop_log_journal"]["inputSchema"])
    changes = {"answered_yes": True, "time": 946684800000}
    payload = {"date": "2000-01-01", "entries": [{"behavior": 1, "changes": changes,
               "expected": {"answered_yes": None, "magnitude": None, "time": None}}]}
    assert not validator.is_valid(payload)
    payload["timezone"] = "UTC"
    assert validator.is_valid(payload)
    changes["time"] = 4102444800000
    assert not validator.is_valid(payload)


def test_sandbox_contains_children_after_gateway_exits(tmp_path, monkeypatch):
    psutil = pytest.importorskip("psutil")
    from evals.food_log.sandbox import environment, process_tree

    monkeypatch.setenv("FOOD_API_KEY", "private-marker")
    monkeypatch.setenv("HERMES_HOME", str(tmp_path / "profile"))
    monkeypatch.setenv("PATH", str(tmp_path / "profile" / "bin"))
    env = environment(tmp_path)
    assert not env["PATH"] and "FOOD_API_KEY" not in env
    assert env["HERMES_HOME"] == str(tmp_path)
    script = (
        "import pathlib, subprocess, sys; "
        "p = subprocess.Popen([sys.executable, '-c', 'import threading; threading.Event().wait(60)']); "
        "pathlib.Path('child').write_text(str(p.pid))"
    )
    with process_tree([sys.executable, "-c", script], tmp_path, env) as proc:
        assert proc.wait(timeout=20) == 0
        child = psutil.Process(int((tmp_path / "child").read_text()))
        assert child.is_running()
    _, alive = psutil.wait_procs([child], timeout=10)
    assert not alive
