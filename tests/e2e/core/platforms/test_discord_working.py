"""A real gateway, SQLite and discord.py against loopback HTTP and WebSocket."""
import base64
import os
import sqlite3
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
    from gateway.run import GatewayRunner

    driver = DiscordDriver()
    wire, channel = driver.standin, driver.group_chat_id
    home = Path(os.environ["HERMES_HOME"])
    token = set_hermes_home_override(home)
    driver.start()
    try:
        monkeypatch.setattr(Route, "BASE", wire.api_base)
        monkeypatch.setattr(DiscordWebSocket, "DEFAULT_GATEWAY", yarl.URL(wire.gateway_url))
        for key, value in driver.gateway_env().items():
            if key.startswith("DISCORD_"):
                monkeypatch.setenv(key, value)
        monkeypatch.setenv("OPENAI_API_KEY", "sk-fake-e2e")
        with FakeLLMServer(lambda _: Text("Logged."), aux=lambda _: Text("Fruit")) as model:
            path = write_hermes_home(home, model.base_url) / "config.yaml"
            config = yaml.safe_load(path.read_text(encoding="utf-8-sig"))
            config.update(driver.gateway_config(), updates={"check": False})
            config["platforms"]["discord"]["extra"]["require_mention"] = False
            config["display"] = {"streaming": False, "busy_input_mode": "queue"}
            path.write_text(yaml.safe_dump(config), encoding="utf-8")
            runner = GatewayRunner()
            assert await runner.start()
            try:
                for food, files in (("plums", []), ("", [wire.attachment("pear.png", PNG, "image/png")])):
                    start = len(wire.calls_of("create_message"))
                    incoming = wire.inbound_message(channel, driver.user_id, food, attachments=files)
                    await async_wait_until(lambda: len(wire.calls_of("create_message")) >= start + 2,
                                           timeout=30, what="receipt and reply")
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
            finally:
                await runner.stop()
        assert not wire.calls_of("add_reaction")
        with closing(sqlite3.connect(home / "state.db")) as db:
            rows = db.execute("SELECT content FROM messages WHERE role = 'assistant'").fetchall()
            assert [text for (text,) in rows if text == "Logged."] == ["Logged.", "Logged."]
    finally:
        driver.stop()
        reset_hermes_home_override(token)
