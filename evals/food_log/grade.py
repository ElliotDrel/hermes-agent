"""Per-checkpoint exact-once grading and aggregate sandbox measurements."""

import json
from collections import Counter
from contextlib import closing
from statistics import median

from .history import DATE, expand
from .metrics import day, distribution, rates, usage
from .snapshot import readonly


def landed(home):
    return [json.loads(line) for path in home.glob("*.jsonl")
            for line in path.read_text(encoding="utf-8").splitlines() if line]


def exactly_once(expected, actual):
    if len(expected) != len(actual):
        return False
    unmatched = actual.copy()
    for write in sorted(expected, key=lambda w: -len(w.args)):
        for item in unmatched:
            if item["tool"] == write.tool and write.args.items() <= item["args"].items():
                unmatched.remove(item)
                break
        else:
            return False
    return True


def replies(home, after):
    with closing(readonly(home / "state.db")) as db:
        return db.execute("""
            SELECT id, content FROM messages WHERE id>? AND role='assistant' AND NOT _compressed_summary
            AND display_kind IS NULL AND coalesce(tool_calls,'[]')='[]' AND length(trim(content))>0
            ORDER BY id
        """, (after,)).fetchall()


def measurements(home, channel, inputs):
    total = Counter()
    tools = Counter()
    seen = set()
    persisted = set()
    summaries = set()
    dates = []
    with closing(readonly(home / "state.db")) as db:
        for session in db.execute("""
            SELECT s.*,coalesce(p.prompt,s.system_prompt,'') AS prompt FROM sessions s
            LEFT JOIN system_prompts p ON p.hash=s.system_prompt_hash
            WHERE source='discord' AND chat_id=? ORDER BY started_at
        """, (str(channel),)):
            total.update(usage(db, session))
            dates.append((day(session["started_at"]), DATE.search(session["prompt"])))
            for row in db.execute("""
                SELECT role, platform_message_id, tool_calls, _compressed_summary, timestamp
                FROM messages WHERE session_id=?
            """, (session["id"],)):
                if row["_compressed_summary"] and row["role"] == "user":
                    summaries.add(row["timestamp"])
                elif row["role"] == "user":
                    persisted.add(row["platform_message_id"])
                for call in json.loads(row["tool_calls"] or "[]"):
                    if call["id"] not in seen:
                        seen.add(call["id"])
                        tools.update(name for name, _ in expand(call["function"]))
    correct_date = bool(dates) and all(
        match and match[1] == dates[0][0].strftime("%A, %B %d, %Y") for _, match in dates)
    return {**rates(total, tools, len(inputs)), "date_correct": correct_date,
            "persisted": len(set(map(str, inputs)) & persisted), "compactions": len(summaries)}


def score(stats):
    n = stats["turns"]
    checks = (stats["writes_exact"], stats["replies"] == n, stats["persisted"] == n,
              stats["date_correct"], stats["compression_ok"])
    ack = stats["ack_ms"]
    per = stats["per_turn"]
    tokens = sum(per[key] for key in ("input_tokens", "cache_write_tokens", "output_tokens"))
    efficiency = {
        "latency": ack["n"] / n / (1 + (ack["median"] or 0) / 1000),
        "tokens": 1 / (1 + tokens / 10000),
        "cache": stats["cache_hit_ratio"] or 0,
        "cost": 1 / (1 + stats["meter_usd"] / n / 0.1),
        "tools": 1 / (1 + max(0, per["calls"] - stats["writes"] / n)),
    }
    value = 80 * sum(checks) / len(checks)
    if all(checks):
        value += 4 * sum(efficiency.values())
    return {"score": round(value, 4), "correct": all(checks), "efficiency": efficiency}


def summarize(rows):
    groups = {}
    for row in rows:
        groups.setdefault((row["ref"], row["case"]), []).append(row)
    return [{"ref": ref, "case": case, "perfect": all(r["correct"] for r in runs),
             **{key: distribution([r[key] for r in runs if r[key] is not None]) for key in
                ("score", "input_tokens", "cache_read_tokens", "output_tokens", "cache_hit_ratio",
                 "usd", "meter_usd", "median_ack_ms", "replies", "writes", "calls")}}
            for (ref, case), runs in groups.items()]


def comparison(rows):
    # A single failed run must stay visible even when the median is perfect.
    scores = {}
    for ref in dict.fromkeys(row["ref"] for row in rows):
        runs = [row for row in rows if row["ref"] == ref]
        values = [r["score"] for r in runs]
        scores[ref] = median(values) if all(r["correct"] for r in runs) else min(values)
    return {"scores": scores, "runs": rows, "summary": summarize(rows)}
