"""Run a private Discord benchmark across isolated git archives."""

import argparse
import asyncio
import json
import os
import tempfile
from contextlib import AsyncExitStack
from pathlib import Path
from urllib.parse import urlsplit

from .budget import Budget, metered
from .driver import connect, observe
from .grade import comparison, exactly_once, landed, measurements, replies, score
from .history import CHANNEL
from .metrics import distribution
from .sandbox import build, configure, gateway
from .scenario import Case, PHOTOS, Step, standard
from .snapshot import RESULTS


def cases(path, photos):
    items = [Case.parse(obj) for obj in json.loads(path.read_text(encoding="utf-8-sig"))] if path else [standard()]
    if not items:
        raise ValueError("Choose at least one scenario")
    for case in items:
        for step in case.steps:
            if len(step.text) > 2000 or step.text.lstrip().startswith("/") or not (step.text or step.photos):
                raise ValueError("Review private inputs. Use 1–2000 characters or a photo, and no slash commands.")
            for name in step.photos:
                file = (photos / name).resolve(strict=True)
                if file.parent != photos.resolve() or not file.is_file():
                    raise ValueError("Photos must stay in the selected folder")
    return items


async def checkpoint(client, home, inputs, start, cursor, budget, timeout):
    loop = asyncio.get_running_loop()
    end = loop.time() + timeout
    while True:
        budget.check()
        rows = replies(home, cursor)
        acks, delivered = observe(inputs, client.events[start:], [r["content"] for r in rows])
        if delivered >= len(inputs) or loop.time() >= end:
            return acks, delivered, rows[-1]["id"] if rows else cursor
        await asyncio.sleep(0.25)


async def compress(client, budget, photos):
    start = len(client.events)
    await client.send_step(Step("/compress", ()), photos)
    deadline = asyncio.get_running_loop().time() + 120
    while not any("Compressed:" in e.text for e in client.events[start:]):
        budget.check()
        if asyncio.get_running_loop().time() >= deadline:
            # A failed command is a measured regression. Grade actual summary rows at the end.
            return
        await asyncio.sleep(0.25)


async def replay(runtime, home, case, client, budget, photos, timeout, key):
    channel = str(client.target)
    inputs, latencies, pending, expected = [], [], [], []
    before = budget.spent
    cursor = delivered = 0
    exact = True
    async with AsyncExitStack() as stack:
        for index, step in enumerate(case.steps):
            if index == 0 or step.before == "restart":
                await stack.aclose()
                await stack.enter_async_context(gateway(
                    runtime, home, channel, str(client.user.id), os.environ["FOOD_BOT_TOKEN"],
                    key))
            if step.before == "compress":
                await compress(client, budget, photos)
            if not pending:
                start = len(client.events)
            budget.check(1)
            pending.append(await client.send_step(step, photos))
            expected.extend(step.expected)
            if step.queued:
                continue
            acks, received, cursor = await checkpoint(client, home, pending, start, cursor, budget, timeout)
            delivered += received
            latencies.extend(acks)
            exact &= exactly_once(expected, landed(home))
            inputs.extend(pending)
            pending.clear()
    result = measurements(home, channel, inputs)
    writes = landed(home)
    ack = distribution(latencies)
    result.update(writes=len(writes), writes_exact=exact and exactly_once(expected, writes),
                  replies=delivered, ack_ms=ack, median_ack_ms=ack["median"],
                  meter_usd=budget.spent - before, calls=result["per_turn"]["calls"] * len(inputs),
                  compression_ok=result["compactions"] >= sum(s.before == "compress" for s in case.steps))
    return {**result, **score(result)}


async def benchmark(args, runtime, items, budget, rows):
    channel, bot = int(os.environ["FOOD_CHANNEL_ID"]), int(os.environ["FOOD_BOT_ID"])
    if str(channel) == CHANNEL or min(channel, bot) <= 0:
        raise ValueError("Use a private test channel and dedicated bots")
    endpoint = os.environ["FOOD_API_BASE"].rstrip("/")
    if urlsplit(endpoint).scheme != "https":
        raise ValueError("Use an HTTPS Chat Completions endpoint")
    model = os.environ["FOOD_MODEL"]
    async with connect(bot, channel, os.environ["FOOD_DRIVER_TOKEN"]) as client, metered(
        budget, model, endpoint, os.environ["FOOD_API_KEY"]
    ) as (url, key):
        for rep in range(args.repeat):
            for index, case in enumerate(items):
                with tempfile.TemporaryDirectory() as tmp:
                    home = Path(tmp)
                    configure(home, runtime, model, url, str(channel), budget.context)
                    result = await replay(runtime, home, case, client, budget, args.photos, args.timeout, key)
                rows.append(dict(ref=runtime.sha, case=index, repeat=rep, **result))
                report = comparison(rows)
                (RESULTS / "comparison.json").write_text(json.dumps(report, indent=2), encoding="utf-8")


async def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--ref", action="append", required=True)
    parser.add_argument("--repeat", type=int, default=1)
    parser.add_argument("--photos", type=Path, default=PHOTOS)
    parser.add_argument("--cases", type=Path)
    parser.add_argument("--max-turns", type=int, default=6)
    parser.add_argument("--max-usd", type=float, default=1)
    parser.add_argument("--timeout", type=int, default=120)
    parser.add_argument("--offline", action="store_true")
    args = parser.parse_args()
    if min(args.repeat, args.timeout) < 1:
        parser.error("Repeat and timeout must be positive")
    RESULTS.mkdir(exist_ok=True)
    rows = []
    if not args.offline:
        items = cases(args.cases, args.photos)
        budget = Budget(args.max_turns, args.max_usd, float(os.environ["FOOD_MAX_USD_PER_M"]),
                        int(os.environ["FOOD_CONTEXT"]))
        if budget.reserve > budget.limit:
            parser.error("--max-usd cannot cover one full-context reservation")
        if sum(len(c.steps) for c in items) * args.repeat * len(args.ref) > budget.turns:
            parser.error("Requested suite exceeds --max-turns")
    for ref in args.ref:
        with tempfile.TemporaryDirectory() as tmp:
            runtime = build(ref, Path(tmp))
            if args.offline:
                from .smoke import smoke

                with tempfile.TemporaryDirectory() as profile:
                    await smoke(runtime, Path(profile))
            else:
                await benchmark(args, runtime, items, budget, rows)
    if rows:
        print(json.dumps(comparison(rows)["scores"], indent=2))


if __name__ == "__main__":
    asyncio.run(main())
