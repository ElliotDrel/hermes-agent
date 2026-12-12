"""Observe Discord delivery, including edits to a Working message and uncached reactions."""

import asyncio
import re
import time
from contextlib import asynccontextmanager
from dataclasses import dataclass

import discord

from .metrics import sent_ms


@dataclass(frozen=True)
class Event:
    at: int
    message: int
    parent: int | None
    text: str = ""
    reaction: bool = False


def observe(inputs, events, replies):
    acks = {}
    visible = {}
    for event in events:
        if event.parent is not None and event.parent not in inputs:
            continue
        if event.reaction:
            if event.parent in inputs and event.at >= sent_ms(event.parent):
                acks.setdefault(event.parent, event.at - sent_ms(event.parent))
        elif any(event.at >= sent_ms(mid) for mid in inputs):
            visible[event.message] = (event.parent, event.text.strip())
    remaining = list(visible.values())
    delivered = 0
    matched = set()
    for reply in replies:
        text = reply.strip()
        if not text or re.match(r"(?i)^(?:working\b|error\b|\u26a0|\u274c)", text):
            continue
        for parent, content in remaining:
            if content == text and parent not in matched:
                if parent is not None:
                    matched.add(parent)
                remaining.remove((parent, content))
                delivered += 1
                break
    return list(acks.values()), delivered


class Driver(discord.Client):
    def __init__(self, bot, channel):
        intents = discord.Intents.none()
        intents.guilds = intents.guild_messages = intents.guild_reactions = intents.message_content = True
        super().__init__(intents=intents, allowed_mentions=discord.AllowedMentions.none())
        self.bot = bot
        self.target = channel
        self.events = []

    async def on_message(self, message):
        if message.author.id == self.bot and message.channel.id == self.target:
            ref = message.reference
            self.events.append(Event(sent_ms(message.id), message.id, ref.message_id if ref else None,
                                     message.content))

    async def on_raw_message_edit(self, payload):
        if payload.channel_id != self.target or "content" not in payload.data:
            return
        for event in reversed(self.events):
            if event.message == payload.message_id:
                self.events.append(Event(event.at, event.message, event.parent, payload.data["content"]))
                break

    async def on_raw_reaction_add(self, payload):
        if payload.user_id == self.bot and payload.channel_id == self.target:
            self.events.append(Event(time.time_ns() // 1_000_000, 0, payload.message_id, reaction=True))

    async def send_step(self, step, photos):
        files = [discord.File(photos / name, filename=f"input{i}{(photos / name).suffix}")
                 for i, name in enumerate(step.photos)]
        sent = await self.get_channel(self.target).send(step.text, files=files)
        return sent.id


@asynccontextmanager
async def connect(bot, channel, token):
    async with Driver(bot, channel) as client:
        task = asyncio.create_task(client.start(token))
        try:
            async with asyncio.timeout(60):
                while not client.is_ready():
                    if task.done():
                        task.result()
                        raise RuntimeError("Driver disconnected")
                    await asyncio.sleep(0.2)
            target = client.get_channel(channel)
            if client.user.id == bot or not isinstance(target, discord.TextChannel):
                raise ValueError("Use distinct test bots and a guild text channel")
            yield client
        finally:
            await client.close()
            await asyncio.gather(task, return_exceptions=True)
