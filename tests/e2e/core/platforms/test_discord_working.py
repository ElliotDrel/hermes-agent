"""A real gateway, SQLite and discord.py against loopback HTTP and WebSocket."""
import asyncio
import base64
import json
import os
import sqlite3
import threading
from contextlib import closing
from pathlib import Path

import pytest
import yarl

import hermes_yaml as yaml
from hermes_constants import reset_hermes_home_override, set_hermes_home_override
from tests.e2e.core.platforms._drv_discord import DiscordDriver
from tests.fakes.fake_llm_provider import FakeLLMServer, Text, write_hermes_home
from tests.waiting import async_wait_until

PNG = base64.b64decode("iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNk+A8AAQUBAScY42YAAAAASUVORK5CYII=")


@pytest.mark.asyncio
async def test_working_precedes_download_and_leaves_only_the_reply(monkeypatch):
    pytest.importorskip("discord")
    from discord.gateway import DiscordWebSocket
    from discord.http import Route
    from gateway.control_socket import GatewayControlServer
    from gateway.run import GatewayRunner
    from gateway.session_authority import initialize_session_authority

    driver = DiscordDriver()
    wire, channel = driver.standin, driver.group_chat_id
    home = Path(os.environ["HERMES_HOME"])
    token = set_hermes_home_override(home)
    release_download = threading.Event()
    download = wire._attachment

    async def delayed(request):
        if request.match_info["filename"] == "meal.png":
            assert await asyncio.to_thread(release_download.wait, 25)
        return await download(request)

    monkeypatch.setattr(wire, "_attachment", delayed)
    try:
        driver.start()
        monkeypatch.setattr(Route, "BASE", wire.api_base)
        monkeypatch.setattr(DiscordWebSocket, "DEFAULT_GATEWAY", yarl.URL(wire.gateway_url))
        for key, value in driver.gateway_env().items():
            if key.startswith("DISCORD_"):
                monkeypatch.setenv(key, value)
        monkeypatch.setenv("OPENAI_API_KEY", "sk-fake-e2e")
        held, release = threading.Event(), threading.Event()

        def meals(request):
            text = str(request["body"]["messages"][-1]["content"])
            if "hold meal" in text:
                held.set()
                assert release.wait(100)
            return Text("Logged.")

        with FakeLLMServer(meals, aux=lambda _: Text("Fruit")) as model:
            path = write_hermes_home(home, model.base_url) / "config.yaml"
            config = yaml.safe_load(path.read_text(encoding="utf-8-sig"))
            config.update(driver.gateway_config(), updates={"check": False}, terminal={"cwd": str(home)},
                          platform_toolsets={"discord": ["file"]})
            config["agent"]["image_input_mode"] = "native"
            config["platforms"]["discord"]["extra"]["require_mention"] = False
            config["display"] = {"streaming": False, "busy_input_mode": "queue",
                                 "busy_text_debounce_seconds": 2, "busy_text_hard_cap_seconds": 10}
            config["platforms"]["discord"]["extra"]["missed_message_backfill"] = {"enabled": True}
            path.write_text(yaml.safe_dump(config), encoding="utf-8")
            runner = GatewayRunner()
            monkeypatch.setattr(runner, "session_control_server", GatewayControlServer(home), raising=False)
            await initialize_session_authority(runner, profile_id="default", instance_id="test-discord")
            assert await runner.start()
            try:
                for food, files in (("plums", []), ("", [wire.attachment("pear.png", PNG, "image/png")])):
                    start = len(wire.calls_of("create_message"))
                    incoming = wire.inbound_message(channel, driver.user_id, food, attachments=files)
                    await async_wait_until(lambda: len(wire.calls_of("create_message")) >= start + 2,
                                           timeout=120, what="receipt and reply")
                    post, reply = wire.calls_of("create_message")[start:start + 2]
                    assert "Working" in post.params["content"]
                    assert (food or "pear.png") in post.params["content"]
                    assert incoming["id"] in post.params["content"]
                    assert not post.params.get("message_reference")
                    if files:
                        assert post.at < wire.calls_of("attachment_download")[0].at
                    assert "Logged." in reply.params["content"]
                    await async_wait_until(
                        lambda: any(c.params["message_id"] == post.response["id"] for c in wire.calls_of("delete_message")),
                        timeout=10, what="confirmed reply retires its receipt")
                assert not wire.calls_of("add_reaction")
                await exercise_queue(driver, home, held, release, release_download)
            finally:
                release_download.set()
                release.set()
                await runner.stop()
        with closing(sqlite3.connect(home / "state.db")) as db:
            rows = db.execute("SELECT content FROM messages WHERE role = 'assistant'").fetchall()
            assert [text for (text,) in rows if text == "Logged."] == ["Logged."] * 5
    finally:
        driver.stop()
        reset_hermes_home_override(token)


async def exercise_queue(driver, home, held, release, release_download):
    channel, wire = driver.group_chat_id, driver.standin
    start = len(wire.calls_of("create_message"))
    wire.inbound_message(channel, driver.user_id, "hold meal")
    await async_wait_until(held.is_set, timeout=90, what="agent is running")
    receipt = wire.calls_of("create_message")[start].response["id"]

    def visible(fragment):
        return any(fragment in msg.text for msg in wire.visible(channel))

    def reacted(method, mid, mark):
        return any(c.params["message_id"] == mid and c.params["emoji"] == mark for c in wire.calls_of(method))

    photo = wire.inbound_message(channel, driver.user_id, "", attachments=[wire.attachment("meal.png", PNG, "image/png")])
    caption = wire.inbound_message(channel, driver.user_id, "plus cheese",
                                   attachments=[wire.attachment("side.png", PNG, "image/png")])
    for mid in (photo["id"], caption["id"]):
        await async_wait_until(lambda: reacted("add_reaction", mid, "1️⃣"), timeout=10, what="same batch number")
    await async_wait_until(lambda: visible("Queue - **1**") and visible("meal.png") and visible("+1"),
                           timeout=10, what="linked queue preview")
    await async_wait_until(lambda: reacted("remove_reaction", caption["id"], "⏳"), timeout=15, what="sealed")
    last = wire.inbound_message(channel, driver.user_id, "dessert")
    await async_wait_until(lambda: reacted("add_reaction", last["id"], "2️⃣"), timeout=10, what="second number")
    await async_wait_until(lambda: visible("Queue - **2**"), timeout=10, what="two batches")
    assert wire.calls_of("attachment_download")[-1].params["filename"] == "side.png"
    release_download.set()
    with closing(sqlite3.connect(home / "state.db")) as db:
        def merged():
            rows = db.execute("SELECT payload_json FROM session_admissions WHERE status = 'queued'")
            envelopes = (json.loads(row[0])["native_text_v1"] for row in rows)
            return any(item["event"].get("member_ids") == [photo["id"], caption["id"]]
                       and len(item["media"]) == 2 for item in envelopes)
        await async_wait_until(merged, timeout=10, what="ordered IDs committed")
    assert [c.params["filename"] for c in wire.calls_of("attachment_download")][-2:] == ["side.png", "meal.png"]
    release.set()
    await async_wait_until(lambda: any(c.params["message_id"] == receipt for c in wire.calls_of("delete_message")),
                           timeout=60, what="final delivery")
    posts = wire.calls_of("create_message")[start:]
    assert sum("⏳ Working" in c.params["content"] for c in posts) == 1
    assert sum("Logged." in c.params["content"] for c in posts) == 3
    edits = [c.params["content"] for c in wire.calls_of("edit_message") if c.params["message_id"] == receipt]
    assert any("meal.png" in body.splitlines()[0] and "+1 more" in body for body in edits)
    assert any("dessert" in body.splitlines()[0] for body in edits)
    assert reacted("remove_reaction", last["id"], "2️⃣")
    with closing(sqlite3.connect(home / "gateway" / "discord_message_recovery.db")) as db:
        for mid in (photo["id"], caption["id"], last["id"]):
            assert db.execute("SELECT status FROM discord_messages WHERE message_id=?", (mid,)).fetchone() == ("responded",)
