"""Offline transport check using the same Discord and provider stand-ins as the E2E suite."""

import asyncio
import json
from decimal import Decimal
from pathlib import Path

from tests.e2e.core.platforms._drv_discord import DiscordDriver
from tests.fakes.fake_llm_provider import FakeLLMServer, Text, ToolCall

from .budget import Budget, metered
from .driver import Event, observe
from .grade import measurements, replies
from .metrics import sent_ms
from .sandbox import configure, gateway
from .scenario import FOOD, PHOTOS, standard


def model(record):
    body = record["body"]
    if body["messages"][-1]["role"] == "tool":
        return Text("Recorded.")
    names = [t["function"]["name"] for t in body.get("tools", [])]
    if FOOD not in names:
        return Text("No ledger.")
    return ToolCall(FOOD, {"name": "Item 2", "serving_grams": 40, "operation_id": "test_002",
                           "date": "2026-01-01", "meal": "lunch"})


async def verify(home, wire, channel, driver, budget):
    for user in (driver.other_user_id, driver.user_id):
        wire.user(user)["bot"] = True
        attachment = wire.attachment("test.jpg", (PHOTOS / "01.jpg").read_bytes(), "image/jpeg")
        message = wire.inbound_message(channel, user, standard().steps[1].text, attachments=[attachment])
    async with asyncio.timeout(180):
        while not any("Recorded." in msg.text for msg in wire.visible(channel)):
            budget.check()
            if any("No ledger." in msg.text for msg in wire.visible(channel)):
                raise RuntimeError("Write schema absent from provider tool list")
            await asyncio.sleep(0.25)
    entries = (home / "carb-manager.jsonl").read_text(encoding="utf-8").splitlines()
    assert len(entries) == 1 and json.loads(entries[0])["tool"] == "log_food"
    assert budget.spent > 0
    mid = int(message["id"])
    events = [Event(sent_ms(m.message_id), int(m.message_id), None, m.text)
              for m in wire.visible(channel)]
    acks, delivered = observe([mid], events, [r["content"] for r in replies(home, 0)])
    stats = measurements(home, channel, [mid])
    print("Offline metrics", stats, "reply count", delivered, flush=True)
    assert delivered == 1 and not acks and stats["persisted"] == 1
    assert stats["input_tokens"] and stats["per_turn"]["by_tool"][FOOD] == 1
    print("Archived gateway, fake Discord, guarded provider and stdio ledger passed.")


async def smoke(runtime, home: Path):
    driver = DiscordDriver()
    driver.start()
    wire = driver.standin
    channel = driver.group_chat_id
    env = driver.gateway_env()
    budget = Budget(1, Decimal(1), Decimal(1), 128000)
    try:
        with FakeLLMServer(model, aux=lambda _: Text("Summary.")) as server:
            async with metered(budget, "fake-model", server.base_url, "local") as (url, key):
                configure(home, runtime, "fake-model", url, channel)
                async with gateway(runtime, home, channel, driver.user_id, env["DISCORD_BOT_TOKEN"], key, env):
                    await verify(home, wire, channel, driver, budget)
    finally:
        driver.stop()
