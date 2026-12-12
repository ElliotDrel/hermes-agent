"""Score and mine a consistent copy of the production Discord history."""

import argparse
import json
import re
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from pathlib import Path

from .metrics import day, distribution, rates, sent_ms, usage
from .scenario import Case, FOOD, Step, WRITES, Write
from .snapshot import RESULTS, snapshot

CHANNEL = "1548795015843553402"
ACK = re.compile(r"\[Discord\] receipt ack \S+ on (\d+) landed (\d+) ms after send")
DATE = re.compile(r"Conversation started: (\w+, \w+ \d+, \d{4})")
KINDS = ("duplicate_write", "missing_write", "no_reply", "redundant_tool", "wrong_date", "stall")


def receipts(logs):
    acks = {}
    for path in logs.glob("gateway.log*"):
        with path.open(encoding="utf-8", errors="replace") as stream:
            for line in stream:
                if match := ACK.search(line):
                    mid, ms = match.groups()
                    acks[mid] = min(int(ms), acks.get(mid, int(ms)))
    return acks


@dataclass
class Turn:
    mid: str
    text: str
    image: bool
    ack: int | None
    tools: Counter = field(default_factory=Counter)
    expected: list[Write] = field(default_factory=list)
    kinds: set[str] = field(default_factory=set)
    reply: float | None = None
    food: int = 0
    duplicates: int = 0
    precedents: dict[str, Step] = field(default_factory=dict)

    @property
    def date(self):
        return str(day(sent_ms(self.mid) / 1000))

    def step(self):
        photos = (f"{self.mid}.jpg",) if self.image else ()
        return Step(self.text, tuple(self.expected), photos)

    def scenario(self):
        if self.reply is None:
            self.kinds.add("no_reply")
        elif self.reply - sent_ms(self.mid) / 1000 >= 120:
            self.kinds.add("stall")
        if self.image and self.tools["vision_analyze"]:
            self.kinds.add("redundant_tool")
        if not self.food and not self.precedents and re.search(r"(?i)^\s*(?:please\s+)?(?:log|record|add)\s+", self.text):
            self.kinds.add("missing_write")
            if not any(w.tool == "log_food" for w in self.expected):
                self.expected.append(Write("log_food", {}))
        return Case(tuple(sorted(self.kinds)), (*self.precedents.values(), self.step()))


def parse_user(content):
    # Multimodal rows use Hermes' JSON envelope. Never replay a local path as an attachment.
    image = '"image_url"' in content
    if image and "[" in content:
        try:
            parts = json.loads(content[content.index("["):])
        except ValueError:
            parts = []
        if parts:
            content = "\n".join(p.get("text", "") for p in parts if isinstance(p, dict))
    return content, image


def expand(fn):
    # Deferred discovery wraps even a single MCP write in tool_call, sometimes a batch.
    raw = fn.get("arguments")
    try:
        args = json.loads(raw) if isinstance(raw, str) else raw
    except ValueError:
        args = {}
    if fn["name"] == "tool_call" and isinstance(args, dict):
        for item in args.get("calls") or [args]:
            if isinstance(item, dict) and item.get("name"):
                yield item["name"], item.get("arguments", {})
    else:
        yield fn["name"], args


def observe_call(turn, name, args, writes):
    turn.tools[name] += 1
    if name not in WRITES or not isinstance(args, dict):
        return
    key = (name, json.dumps(args, sort_keys=True, separators=(",", ":")))
    target = Write(name.split("__")[-1], {k: v for k, v in args.items() if k != "operation_id"})
    if key in writes:
        turn.duplicates += 1
        turn.kinds.add("duplicate_write")
        original = writes[key]
        if original.mid and original is not turn:
            turn.precedents[original.mid] = original.step()
    else:
        writes[key] = turn
        turn.expected.append(target)


@dataclass
class Bucket:
    turns: int = 0
    cost: Counter = field(default_factory=Counter)
    tools: Counter = field(default_factory=Counter)
    acks: list[int] = field(default_factory=list)
    foods: int = 0
    duplicates: int = 0
    compactions: int = 0

    def add(self, turn, share):
        self.turns += 1
        self.cost.update(share)
        self.tools.update(turn.tools)
        self.foods += turn.food
        self.duplicates += turn.duplicates
        if turn.ack is not None:
            self.acks.append(turn.ack)

    def report(self):
        return {
            **rates(self.cost, self.tools, self.turns),
            "foods": self.foods,
            "foods_per_turn": round(self.foods / self.turns, 4) if self.turns else None,
            "duplicate_writes": self.duplicates,
            "compactions": self.compactions,
            "ack_ms": distribution(self.acks),
        }


def is_food_receipt(body):
    return (isinstance(body, str) and re.search(r"(?i)\bsuccess\b\W+true", body)
            and not re.search(r"(?i)\breplayed\b\W+true", body))


def apply_calls(calls, successful):
    writes = {}
    for cid, (turn, fn) in calls.items():
        for name, args in expand(fn):
            observe_call(turn, name, args, writes)
            if cid in successful and name == FOOD:
                turn.food += 1
                successful.remove(cid)


def transcript(db, session, acks, compactions):
    turns = {}
    calls = {}
    unlinked = Turn("", "", False, None)
    current = unlinked
    successful = set()
    for row in db.execute("""
        SELECT role, platform_message_id, timestamp, tool_calls, tool_call_id, display_kind,
               _compressed_summary, (role='user' AND api_content LIKE '%image_url%'), CASE WHEN role='user' OR tool_name=? THEN content
               ELSE length(content) END AS body
        FROM messages WHERE session_id=? ORDER BY id
    """, (FOOD, session["id"])):
        role, mid, stamp, raw, cid, display, summary, native, body = row
        if summary:
            if role == "user":
                compactions.add(stamp)
            continue
        if role == "user" and mid and mid.isdecimal() and not display:
            if mid not in turns:
                text, image = parse_user(body or "")
                turns[mid] = Turn(mid, text, bool(image or native), acks.get(mid))
            current = turns[mid]
        elif role == "assistant" and raw:
            for call in json.loads(raw):
                calls.setdefault(call["id"], (current, call["function"]))
        elif role == "assistant" and current.mid and body and not display:
            if current.reply is None and stamp >= sent_ms(current.mid) / 1000:
                current.reply = stamp
        elif role == "tool" and is_food_receipt(body):
            successful.add(cid)
    apply_calls(calls, successful)
    return turns.values(), unlinked


def analyze(db, channel, acks):
    sessions = db.execute("""
        SELECT s.*, coalesce(p.prompt,s.system_prompt,'') AS prompt
        FROM sessions s LEFT JOIN system_prompts p ON p.hash=s.system_prompt_hash
        WHERE s.source='discord' AND s.chat_id=? ORDER BY s.started_at
    """, (channel,))
    roots = {}
    revisions, dates = defaultdict(Bucket), defaultdict(Bucket)
    combined = Bucket()
    cases = []
    unlinked_calls = 0
    for session in sessions:
        root = roots.get(session["parent_session_id"], day(session["started_at"]))
        roots[session["id"]] = root
        summaries = set()
        turns, unlinked = transcript(db, session, acks, summaries)
        unlinked_calls += sum(unlinked.tools.values())
        revision = revisions[str(session["runtime_revision"])]
        start = dates[str(day(session["started_at"]))]
        for bucket in (combined, revision, start):
            bucket.tools.update(unlinked.tools)
            bucket.foods += unlinked.food
            bucket.duplicates += unlinked.duplicates
        if not turns:
            for bucket in (combined, revision, start):
                bucket.cost.update(usage(db, session))
            continue
        for stamp in summaries:
            dates[str(day(stamp))].compactions += 1
        combined.compactions += len(summaries)
        revision.compactions += len(summaries)
        stamp = DATE.search(session["prompt"])
        if stamp and stamp[1] != root.strftime("%A, %B %d, %Y"):
            next(iter(turns)).kinds.add("wrong_date")
        # No per-request usage timestamps. Apportion each multi-day session by its daily turns.
        share = {k: v / len(turns) for k, v in usage(db, session).items()}
        for turn in turns:
            for bucket in (combined, revision, dates[turn.date]):
                bucket.add(turn, share)
            case = turn.scenario()
            if case.kinds:
                cases.append(case.json())
    counts = Counter(kind for case in cases for kind in case["kinds"])
    return {
        "all": combined.report(),
        "calls_before_first_discord_id": unlinked_calls,
        "daily_usage_method": "America/New_York. Session usage allocated in proportion to daily turns.",
        "by_day": {k: b.report() for k, b in sorted(dates.items())},
        "by_runtime_revision": {k: b.report() for k, b in revisions.items()},
        "candidates": {k: counts[k] for k in KINDS},
        "case_count": len(cases),
    }, cases


def save(report, cases):
    RESULTS.mkdir(exist_ok=True)
    for name, data in (("cases", cases), ("scorecard", report)):
        (RESULTS / f"{name}.json").write_text(json.dumps(data, indent=2), encoding="utf-8")
    total = report["all"]
    per = total["per_turn"]
    summary = f"""# Discord scorecard

{total['turns']} distinct Discord turns, {total['compactions']} summary checkpoints.
{total['foods']} confirmed new food receipts, {total['duplicate_writes']} repeated write attempts.
First logged reaction in ms (matched messages only) {total['ack_ms']}.

Per turn USD {per.get('usd')}, input {per.get('input_tokens')}, cache reads {per.get('cache_read_tokens')},
output {per.get('output_tokens')}, hit ratio {total['cache_hit_ratio']}, calls {per.get('calls')}.
{report['daily_usage_method']}

{report['case_count']} private replay candidates (overlapping) {report['candidates']}.
"""
    (RESULTS / "summary.md").write_text(summary, encoding="utf-8")
    print(summary)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--profile", type=Path, required=True)
    parser.add_argument("--channel", default=CHANNEL)
    args = parser.parse_args()
    with snapshot(args.profile / "state.db") as db:
        save(*analyze(db, args.channel, receipts(args.profile / "logs")))


if __name__ == "__main__":
    main()
