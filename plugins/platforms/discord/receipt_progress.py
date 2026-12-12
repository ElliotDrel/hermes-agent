"""Discord owns the temporary post. A slow POST never blocks agent work."""
from __future__ import annotations

import asyncio
import logging

from discord import AllowedMentions, DiscordException

from gateway.platforms.event import DeliveryVerdict, TurnPresentation


class Working(TurnPresentation):
    def __init__(self, adapter, channel, source, text, attachments):
        self.done = asyncio.Event()
        channel_id = source.parent_chat_id if source.auto_thread_created else source.chat_id
        url = f"https://discord.com/channels/{source.guild_id or '@me'}/{channel_id}/{source.message_id}"
        name = text or (f"📎 {attachments[0].filename}" if attachments else source.message_id)
        body = f'↪ **["{name[:60]}"]({url})**\n⏳ Working'
        task = asyncio.create_task(self._post(adapter, channel, body))
        adapter._background_tasks.add(task)
        task.add_done_callback(adapter._background_tasks.discard)

    async def _post(self, adapter, channel, body):
        try:
            async with asyncio.timeout(60):
                post = await channel.send(content=body, allowed_mentions=AllowedMentions.none())
                await adapter._nonconversational_messages.mark_many([str(post.id)])
            await self.done.wait()
            if self.verdict == DeliveryVerdict.DELIVERED:
                async with asyncio.timeout(15):
                    await post.delete()
        except (DiscordException, OSError, TimeoutError):
            logging.getLogger(__name__).warning("Working post unavailable", exc_info=True)

    def finish(self, verdict: DeliveryVerdict) -> None:
        self.verdict = verdict
        self.done.set()
