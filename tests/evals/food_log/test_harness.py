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
            add("user", "private-marker", str(mid))
            add("assistant", calls=json.dumps([{"id": cid, "function": wrapped}]))
            add("tool", json.dumps({"success": True, "replayed": cid == "retry"}), tool=cid, name=FOOD)
        add("assistant", "done", offset=125)
        add("user", summary=1)
        add("user", "Log private-marker", str(mid + (86400000 << 22)), offset=86400)
        add("assistant", calls=json.dumps([{"id": "vision", "function": {"name": "vision_analyze"}}]))
        db.execute("UPDATE messages SET api_content='image_url' WHERE id=12")
        db.commit()
        (tmp_path / "gateway.log").write_text(
            f"[Discord] receipt ack eyes on {mid} landed 45 ms after send\n", encoding="utf-8")
        with snapshot.snapshot(path) as copy:
            report, cases = analyze(copy, "42", receipts(tmp_path))
            with pytest.raises(sqlite3.OperationalError):
                copy.execute("DELETE FROM messages")
            assert db.execute("SELECT count(*) FROM messages").fetchone()[0] == 13
    assert not list(snapshot.RESULTS.iterdir())
    assert "private-marker" not in json.dumps(report) + capsys.readouterr().out
    total = report["all"]
    assert total["turns"] == 2 and total["ack_ms"]["median"] == 45
    assert total["foods"] == total["duplicate_writes"] == total["compactions"] == 1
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
    summary = comparison([row, row, {**row, "score": 64, "correct": False}])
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
