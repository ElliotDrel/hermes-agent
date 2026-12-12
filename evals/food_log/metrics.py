"""Aggregate only. One unit of usage is a session, including auxiliary tasks once."""

from collections import Counter
from datetime import datetime
from statistics import median
from zoneinfo import ZoneInfo

TOKENS = ("input_tokens", "cache_read_tokens", "cache_write_tokens", "output_tokens")


def sent_ms(message_id):
    return (int(message_id) >> 22) + 1420070400000


def day(seconds):
    return datetime.fromtimestamp(seconds, ZoneInfo("America/New_York")).date()


def usage(db, session):
    rows = db.execute("SELECT * FROM session_model_usage WHERE session_id=? AND task != ''",
                      (session["id"],)).fetchall()
    total = Counter()
    # The empty task is already the main session counter.
    for row in [session, *rows]:
        for key in TOKENS:
            total[key] += row[key] or 0
        price = row["estimated_cost_usd"]
        # Auxiliary storage coalesces absent prices to zero and records no status.
        if row is not session and not price:
            price = row["actual_cost_usd"] or None
        elif price is None:
            price = row["actual_cost_usd"]
        total["unpriced"] += int(price is None and bool(row["api_call_count"]))
        total["usd"] += price or 0
    return total


def distribution(values):
    if not values:
        return {"n": 0, "median": None, "p95": None}
    ordered = sorted(values)
    return {"n": len(values), "median": median(ordered), "p95": ordered[(95 * len(values) - 1) // 100]}


def rates(total, tools, turns):
    cached = total["cache_read_tokens"]
    inputs = total["input_tokens"] + cached
    return {
        "turns": turns,
        "cache_hit_ratio": cached / inputs if inputs else None,
        "usd": None if total["unpriced"] else round(total["usd"], 8),
        "known_usd": round(total["usd"], 8),
        **{key: round(total[key], 3) for key in TOKENS},
        "per_turn": {
            **{k: round(total[k] / turns, 6) for k in TOKENS},
            "usd": None if total["unpriced"] else round(total["usd"] / turns, 6),
            "calls": round(sum(tools.values()) / turns, 4),
            "by_tool": {k: round(v / turns, 5) for k, v in sorted(tools.items())},
        } if turns else {},
    }
