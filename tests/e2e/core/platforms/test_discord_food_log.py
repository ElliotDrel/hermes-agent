"""Food logging through Discord's wire, a real gateway, SQLite, and stdio MCP."""

from __future__ import annotations

import asyncio
import base64
import json
import os
import re
import sqlite3
import sys
import threading
import time
from contextlib import asynccontextmanager, closing
from itertools import pairwise
from pathlib import Path

import pytest
import yarl

import hermes_yaml as yaml
from gateway.run import GatewayRunner, _discover_gateway_mcp_tools, _shutdown_mcp_servers_nonblocking
from hermes_constants import reset_hermes_home_override, set_hermes_home_override
from tests.e2e.core._pending_fixes import known_failure
from tests.e2e.core.platforms._drv_discord import DiscordDriver
from tests.e2e.core.platforms._helpers import Director
from tests.fakes.fake_llm_provider import FakeLLMServer, Text, ToolCall, write_hermes_home
from tests.waiting import async_wait_until

BUSY = ("apple", "rice")
TURNS = (("oats",), ("berries",), ("yogurt",), ("toast",), BUSY, ("pear",))
MEALS = tuple(food for turn in TURNS for food in turn)
SUMMARY = "Food log so far: 40 grams of oats and 40 grams of berries."
IMAGE_DESCRIPTION = "The attached photo shows a bowl of berries."
WRITE_TOOL = "mcp__food__log_food"
TOOL_ERROR = "Food-log write did not return its receipt."
PNG = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNk+A8AAQUBAScY42YAAAAASUVORK5CYII="
)


def entry(food: str) -> dict:
    return {"food": food, "grams": 40}


def reply(food: str) -> str:
    return f"Logged 40 g of {food}."


def has_image(message):
    content = message.get("content")
    return isinstance(content, list) and any(
        part["type"] == "image_url" and part["image_url"]["url"].startswith("data:image/")
        for part in content
    )


def auxiliary_reply(record):
    return Text(IMAGE_DESCRIPTION if any(map(has_image, record["body"]["messages"])) else SUMMARY)


class FoodModel:
    def __init__(self) -> None:
        self.requests = []
        self.started_at = {}
        self.release = threading.Event()

    def __call__(self, record: dict):
        body = record["body"]
        messages = body["messages"]
        user_index = max(i for i, message in enumerate(messages) if message["role"] == "user")
        foods = re.findall(r"Log 40 g of (\w+)\.", Director._text(messages[user_index]))
        if not foods or any(food not in MEALS for food in foods):
            return Text("Unexpected food-log request.")
        self.requests.append((tuple(foods), body))
        for food in foods:
            self.started_at.setdefault(food, time.monotonic())
        results = [message["content"] for message in messages[user_index + 1:] if message["role"] == "tool"]
        for food, result in zip(foods, results, strict=False):
            if f"Recorded 40 g of {food}." not in str(result):
                return Text(TOOL_ERROR)
        if len(results) < len(foods):
            food = foods[len(results)]
            if food == "toast":
                assert self.release.wait(30), "test never released the held turn"
            return ToolCall(WRITE_TOOL, entry(food))
        final = "\n".join(map(reply, foods))
        if foods == ["oats"]:
            # Give /compress a removable exchange larger than its summary wrapper.
            details = "\n".join(f"Recipe note {index}: weigh the rolled oats before cooking."
                                for index in range(100))
            return Text(f"{details}\n\n{final}")
        return Text(final)


def configure(home: Path, tmp_path: Path, discord: DiscordDriver, provider: FakeLLMServer, monkeypatch):
    config_path = write_hermes_home(home, provider.base_url) / "config.yaml"
    config = yaml.safe_load(config_path.read_text(encoding="utf-8-sig"))
    config.update(discord.gateway_config())
    extra = config["platforms"]["discord"]["extra"]
    extra.update(require_mention=False, text_batch_delay_seconds=0, text_batch_split_delay_seconds=0)
    config["display"] = {"busy_input_mode": "queue", "streaming": True, "tool_progress": "all"}
    config["platform_toolsets"] = {"discord": ["file", "food"]}
    config["agent"]["image_input_mode"] = "native"
    config["terminal"] = {"cwd": str(tmp_path)}
    config["tools"] = {"tool_search": {"enabled": "off"}}
    config["updates"] = {"check": False}
    ledger = tmp_path / "food.jsonl"
    config["mcp_servers"] = {
        "food": {
            "command": sys.executable,
            "args": [str(Path(__file__).with_name("_food_log_server.py")), str(ledger)],
            "trust": "full",
            "connect_timeout": 60,
        },
    }
    config_path.write_text(yaml.safe_dump(config), encoding="utf-8")
    for key, value in discord.gateway_env().items():
        if key.startswith("DISCORD_"):
            monkeypatch.setenv(key, value)
    monkeypatch.setenv("OPENAI_API_KEY", "sk-fake-e2e")
    return ledger


def route_discord_sdk(discord_sdk, discord, monkeypatch):
    """Repoint the SDK to the loopback wire and observe delivery of each WS event."""
    monkeypatch.setattr(discord_sdk.http.Route, "BASE", discord.standin.api_base)
    monkeypatch.setattr(discord_sdk.gateway.DiscordWebSocket, "DEFAULT_GATEWAY", yarl.URL(discord.standin.gateway_url))
    delivered = {}
    register = discord_sdk.Client.event

    def event(client, callback):
        if callback.__name__ != "on_message":
            return register(client, callback)

        async def on_message(message):
            await callback(message)
            delivered[str(message.id)] = True

        return register(client, on_message)

    monkeypatch.setattr(discord_sdk.Client, "event", event)
    return delivered


def observe_photo_order(sdk, monkeypatch):
    # Record SDK dispatch synchronously. Two concurrent HTTP requests can arrive out of order.
    events = []
    react = sdk.Message.add_reaction
    typing = sdk.http.HTTPClient.send_typing
    download = sdk.http.HTTPClient.get_from_cdn

    def add_reaction(message, emoji):
        events.append(("add_reaction", str(message.id)))
        return react(message, emoji)

    def send_typing(client, channel_id):
        events.append(("typing", str(channel_id)))
        return typing(client, channel_id)

    def get_from_cdn(client, url):
        events.append(("GET", url))
        return download(client, url)

    monkeypatch.setattr(sdk.Message, "add_reaction", add_reaction)
    monkeypatch.setattr(sdk.http.HTTPClient, "send_typing", send_typing)
    monkeypatch.setattr(sdk.http.HTTPClient, "get_from_cdn", get_from_cdn)
    return events


@asynccontextmanager
async def gateway(home):
    # The E2E conftest imports gateway.run before pytest creates this test's home.
    token = set_hermes_home_override(home)
    try:
        runner = GatewayRunner()
        try:
            await _discover_gateway_mcp_tools(runner.config)
            try:
                assert await asyncio.wait_for(runner.start(), 90), "gateway failed to start"
                yield
            finally:
                await asyncio.wait_for(runner.stop(), 40)
        finally:
            await _shutdown_mcp_servers_nonblocking(config=runner.config)
    finally:
        reset_hermes_home_override(token)


class FoodChat:
    def __init__(self, driver, delivered):
        self.wire = driver.standin
        self.channel = driver.group_chat_id
        self.user = driver.user_id
        self.delivered = delivered
        self.inputs = {}
        self.wire.add_text_channel(self.channel, "food-log")

    async def send(self, food, photo=False):
        attachments = [self.wire.attachment("meal.png", PNG, "image/png")] if photo else []
        content = food if food.startswith("/") else f"[in:{food}] Log 40 g of {food}."
        message = self.wire.inbound_message(self.channel, self.user, content, attachments=attachments, dispatch=False)
        receipt = time.monotonic()
        self.wire.dispatch("MESSAGE_CREATE", message)
        self.inputs[food] = (message["id"], receipt)
        await async_wait_until(lambda: message["id"] in self.delivered, timeout=15,
                               what=f"Discord handler received {food}")

    async def see(self, text):
        def matching_reply():
            return next((m.text for m in self.wire.visible(self.channel) if text in m.text or TOOL_ERROR in m.text), None)

        message = await async_wait_until(matching_reply, timeout=60,
                                         what=f"Discord reply in #food-log containing {text!r}")
        assert text in message, message

    async def see_meal(self, food, model):
        await async_wait_until(lambda: food in model.started_at, timeout=60,
                               what=f"first model request for {food}")
        request = next(body for foods, body in model.requests if food in foods)
        names = [tool["function"]["name"] for tool in request["tools"]]
        assert WRITE_TOOL in names, f"MCP write tool absent from provider request: {names}"
        await self.see(reply(food))

    def acknowledgement(self, food, model_at):
        message, receipt = self.inputs[food]
        calls = self.wire.calls_of("typing", "add_reaction")
        acks = [
            call for call in calls if not call.faulted and receipt <= call.at < model_at
            and str(call.params.get("channel_id")) == self.channel
            and (call.method != "add_reaction" or str(call.params.get("message_id")) == message)
        ]
        first = min(acks, key=lambda call: call.at, default=None)
        download = self.wire.calls_of("attachment_download")
        downloaded = next((call.at for call in download if receipt <= call.at < model_at), None)
        elapsed = None if first is None else first.at - receipt
        download_elapsed = None if downloaded is None else downloaded - receipt
        kind = first.params.get("emoji", first.method) if first else None
        print(f"{food} acknowledgement={kind} at {elapsed!r}s, attachment GET={download_elapsed!r}s")
        # Allow headroom for a loaded Windows worker while still requiring a pre-model receipt.
        assert first is not None and elapsed < 5, f"{food} did not acknowledge within 5 seconds: {elapsed}"
        if food == "berries":
            assert downloaded is not None
        return {(call.method, message if call.method == "add_reaction" else self.channel) for call in acks}


def database_rows(home):
    with closing(sqlite3.connect(home / "state.db", timeout=5)) as db:
        sessions = dict(db.execute("SELECT id, parent_session_id FROM sessions WHERE source = 'discord'"))
        transcript = db.execute(
            "SELECT id, session_id, role, content FROM messages ORDER BY id"
        ).fetchall()
    return sessions, transcript


def prefix_differences(previous, current):
    def wire(value):
        return json.dumps(value, ensure_ascii=False, separators=(",", ":")).encode()

    before = previous["messages"]
    after = current["messages"][:len(before)]
    return [
        name for name, old, new in (
            ("tool definitions", previous["tools"], current["tools"]),
            ("system prompt", before[0], after[0]),
            ("earlier messages", before[1:], after[1:]),
        ) if wire(old) != wire(new)
    ]


def persisted_turns(rows):
    return [
        (session, tuple(foods))
        for _, session, role, content in rows
        if role == "user" and (foods := re.findall(r"\[in:(\w+)\]", content or ""))
    ]


@pytest.mark.asyncio
async def test_discord_food_log(tmp_path, monkeypatch, subtests):
    # The E2E conftest supplies a placeholder top-level discord module without the SDK.
    pytest.importorskip("discord.gateway")
    discord_sdk = pytest.importorskip("discord")
    pytest.importorskip("mcp")
    home = Path(os.environ["HERMES_HOME"])
    driver = DiscordDriver()
    model = FoodModel()
    try:
        driver.start()
        with FakeLLMServer(model, aux=auxiliary_reply) as provider:
            ledger = configure(home, tmp_path, driver, provider, monkeypatch)
            chat = FoodChat(driver, route_discord_sdk(discord_sdk, driver, monkeypatch))
            async with gateway(home):
                await chat.send("oats")
                await chat.see_meal("oats", model)
                chat.acknowledgement("oats", model.started_at["oats"])
                with monkeypatch.context() as photo_patch:
                    photo_order = observe_photo_order(discord_sdk, photo_patch)
                    await chat.send("berries", photo=True)
                    await chat.see_meal("berries", model)
                    acks = chat.acknowledgement("berries", model.started_at["berries"])
                original_sessions, original_rows = database_rows(home)

                await chat.send("/compress")
                await chat.see("Compressed:")
                await chat.send("yogurt")
                await chat.see(reply("yogurt"))
                compacted_sessions, compacted_rows = database_rows(home)

            async with gateway(home):
                await chat.send("toast")
                try:
                    await async_wait_until(lambda: model.started_at.get("toast"), timeout=20,
                                           what="model is holding the fourth turn open")
                    for food in BUSY:
                        await chat.send(food)
                finally:
                    model.release.set()
                await chat.see(reply("rice"))
                await chat.send("pear")
                await chat.see_meal("pear", model)
            restarted_sessions, restarted_rows = database_rows(home)

        assert [json.loads(line) for line in ledger.read_text(encoding="utf-8-sig").splitlines()] == [
            entry(food) for food in MEALS
        ]
        visible = [message.text for message in chat.wire.visible(chat.channel)]
        assert re.findall(r"Logged 40 g of (\w+)\.", "\n".join(visible)) == list(MEALS)
        # Each write needs one tool call, then the turn ends with a single reply.
        # Check the latest user input on every request, including the fresh turn after the burst.
        assert [foods for foods, _ in model.requests] == [
            turn for turn in TURNS for _ in range(len(turn) + 1)
        ]
        histories = {}
        for foods, body in model.requests:
            histories.setdefault(foods[0], body["messages"])
        berries = histories["berries"]
        assert any("[in:oats]" in Director._text(message) for message in berries[:-1])
        assert any(message["role"] == "assistant" and reply("oats") in Director._text(message) for message in berries)
        assert "Recipe note 0:" in json.dumps(berries)
        assert "Recipe note " not in json.dumps(histories["yogurt"])
        assert "[in:berries]" in Director._text(berries[-1])
        assert has_image(berries[-1]) or (
            IMAGE_DESCRIPTION in Director._text(berries[-1])
            and any(has_image(message) for request in provider.aux_requests()
                    for message in request["messages"])
        ), "neither the image nor its provider-generated description reached the food-log turn"
        assert original_sessions and original_sessions.keys() <= compacted_sessions.keys() <= restarted_sessions.keys()
        assert [turn for _, turn in persisted_turns(original_rows)] == list(TURNS[:2])
        assert set(original_rows) <= set(compacted_rows) <= set(restarted_rows)
        for food, earlier in (("yogurt", SUMMARY), ("toast", reply("yogurt"))):
            assert earlier in json.dumps(histories[food], ensure_ascii=False)
        # Compaction can replay earlier exchanges. Every later input must persist in the continuation.
        continuation = persisted_turns(compacted_rows)[-1][0]
        assert [(session, turn) for session, turn in persisted_turns(restarted_rows)
                if turn[0] in MEALS[2:]] == [(continuation, turn) for turn in TURNS[2:]]
        assert continuation in original_sessions or compacted_sessions[continuation] in original_sessions

        differences = {}
        for (previous, before), (current, after) in pairwise(model.requests):
            if previous != current:
                differences[previous[0], current[0]] = prefix_differences(before, after)
        print(f"Provider prefix differences by transition: {differences}")
        assert acks.intersection(photo_order) and any(method == "GET" for method, _ in photo_order)
        first_get = next(i for i, (method, _) in enumerate(photo_order) if method == "GET")
        with subtests.test(contract="schedule the photo acknowledgement before the first attachment GET"):
            with known_failure(
                "photo acknowledgement scheduled after first attachment GET",
                "discord-overlay: the Discord overlay closes the pre-download acknowledgement gap",
            ):
                assert acks.intersection(photo_order[:first_get]), (
                    f"photo acknowledgement scheduled after first attachment GET: {photo_order}"
                )

        with subtests.test(contract="ordinary turns preserve the provider prefix"):
            ordinary = {pair: diff for pair, diff in differences.items()
                        if pair != ("berries", "yogurt") and diff}
            assert not ordinary, f"provider prefix changed: {ordinary}"
    finally:
        driver.stop()
