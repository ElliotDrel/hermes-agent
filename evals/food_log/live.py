"""Run a private Discord benchmark across isolated git archives."""

import argparse
import asyncio
import json
import os
import tempfile
from contextlib import AsyncExitStack
from decimal import Decimal
from pathlib import Path
from urllib.parse import urlsplit

from .budget import Budget, metered
from .driver import connect, observe
from .grade import checkpoints, comparison, exactly_once, landed, measurements, replies, score
from .metrics import distribution
from .sandbox import build, configure, gateway, protected
from .scenario import Case, PHOTOS, Step, standard
from .snapshot import RESULTS


def cases(path, photos):
    if protected(photos) or (path and protected(path)):
        raise ValueError("Use reviewed inputs outside the production profile and runtime")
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


async def compress(client, budget, photos, home):
    start = len(client.events)
    previous = checkpoints(home)
    command = await client.send_step(Step("/compress", ()), photos)
    deadline = asyncio.get_running_loop().time() + 120
    while True:
        if any("Compressed:" in e.text and e.parent in (None, command) for e in client.events[start:]):
            if checkpoints(home) - previous:
                return True
        budget.check()
        if asyncio.get_running_loop().time() >= deadline:
            return False
        await asyncio.sleep(0.25)


async def replay(runtime, home, case, client, budget, photos, timeout, key):
    channel = str(client.target)
    inputs, latencies, pending, expected = [], [], [], []
    before = budget.spent
    cursor = delivered = 0
    exact = compression_ok = True
    async with AsyncExitStack() as stack:
        for index, step in enumerate(case.steps):
            if index == 0 or step.before == "restart":
                await stack.aclose()
                await stack.enter_async_context(gateway(
                    runtime, home, channel, str(client.user.id), os.environ["FOOD_BOT_TOKEN"],
                    key))
            if step.before == "compress":
                compression_ok &= await compress(client, budget, photos, home)
            if not pending:
                start = len(client.events)
            budget.check(1)
            pending.append(await client.send_step(step, photos))
            expected.extend(step.expected)
            if step.queued:
                continue
            acks, received, cursor = await checkpoint(client, home, pending, start, cursor, budget, timeout)
            delivered += min(received, len(pending))
            latencies.extend(acks)
            exact &= exactly_once(expected, landed(home))
            inputs.extend(pending)
            pending.clear()
    budget.check()
    if budget.reserved:
        raise RuntimeError("Unsettled provider usage")
    result = measurements(home, channel, inputs)
    writes = landed(home)
    ack = distribution(latencies)
    result.update(writes=len(writes), writes_exact=exact and exactly_once(expected, writes),
                  replies=delivered, ack_ms=ack, median_ack_ms=ack["median"],
                  meter_usd=float(budget.spent - before), calls=result["per_turn"]["calls"] * len(inputs),
                  compression_ok=compression_ok)
    return {**result, **score(result)}


async def benchmark(args, runtime, items, budget, rows):
    channel, bot = int(os.environ["FOOD_CHANNEL_ID"]), int(os.environ["FOOD_BOT_ID"])
    production = int(os.environ["FOOD_PRODUCTION_CHANNEL_ID"])
    if channel == production or min(channel, bot, production) <= 0:
        raise ValueError("Use a private test channel and dedicated bots")
    endpoint = os.environ["FOOD_API_BASE"].rstrip("/")
    parsed = urlsplit(endpoint)
    if parsed.scheme != "https" or not parsed.hostname or parsed.username or parsed.query or parsed.fragment:
        raise ValueError("Use an HTTPS Chat Completions endpoint")
    model = os.environ["FOOD_MODEL"]
    if os.environ["FOOD_DRIVER_TOKEN"] == os.environ["FOOD_BOT_TOKEN"]:
        raise ValueError("Use two dedicated bot credentials")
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


async def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--ref", action="append", required=True)
    parser.add_argument("--repeat", type=int, default=1)
    parser.add_argument("--photos", type=Path, default=PHOTOS)
    parser.add_argument("--cases", type=Path)
    parser.add_argument("--max-turns", type=int, default=6)
    parser.add_argument("--max-usd", default="1")
    parser.add_argument("--timeout", type=int, default=120)
    parser.add_argument("--offline", action="store_true")
    args = parser.parse_args()
    if min(args.repeat, args.timeout) < 1:
        parser.error("Repeat and timeout must be positive")
    if protected(RESULTS) or protected(Path(tempfile.gettempdir())):
        parser.error("Run from an isolated checkout and temporary directory")
    RESULTS.mkdir(exist_ok=True)
    rows, planned = [], set()
    output = RESULTS / "comparison.json"
    if not args.offline:
        output.write_text(json.dumps({"complete": False}), encoding="utf-8")
        items = cases(args.cases, args.photos)
        budget = Budget(args.max_turns, Decimal(args.max_usd), Decimal(os.environ["FOOD_MAX_USD_PER_M"]),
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
                slots = {(runtime.sha, i, rep) for i in range(len(items)) for rep in range(args.repeat)}
                if slots & planned:
                    raise ValueError("Choose distinct commits")
                planned.update(slots)
                await benchmark(args, runtime, items, budget, rows)
    if not args.offline:
        budget.check()
        report = comparison(rows, planned)
        output.write_text(json.dumps({"complete": True, **report}, indent=2), encoding="utf-8")
        print(json.dumps(report["scores"], indent=2))


if __name__ == "__main__":
    asyncio.run(main())
