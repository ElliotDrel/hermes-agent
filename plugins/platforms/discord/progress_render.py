"""Pure Discord formatting. Never split a preview link across edits."""
import re
from dataclasses import dataclass
from typing import Literal

from gateway.platforms.event import Batch


@dataclass(frozen=True)
class Activity:
    kind: Literal["tool", "message"]
    text: str


def keycap(number: int) -> str:
    return f"{number}️⃣" if 0 < number < 10 else "🔟" if number == 10 else ""


def _link(batch: Batch, guild: str, width: int) -> str:
    first = batch.members[0]
    text = " ".join(first.preview.split())
    if len(text) > width:
        text = text[:width - 1] + "…"
    text = re.sub(r"([\\[\]()_*~|`])", r"\\\1", text)
    return f'["{text}"](https://discord.com/channels/{guild}/{first.channel_id}/{first.message_id})'


def render(active: Batch, queue: tuple[Batch, ...], guild: str, status: str, log: list[Activity]) -> str:
    more = len(active.members) - 1
    header = f"↪ **{_link(active, guild, 60)}**" + (f" +{more} more" if more else "")
    if queue:
        entries = []
        for batch in queue[:3]:
            item = f"{keycap(batch.number) or '⏳'} {_link(batch, guild, 25)}"
            entries.append(item + (f" +{len(batch.members) - 1}" if len(batch.members) > 1 else ""))
        if len(queue) > 3:
            entries.append(f"+{len(queue) - 3} more")
        header += f"\nQueue - **{len(queue)}** - " + " | ".join(entries)
    header += "\n⏳ Working · " + status[:180]
    space = 2000 - len(header)
    tail = []
    for entry in reversed(log):
        if len(entry.text) + 1 > space - 60:
            if not tail:
                tail.append(entry.text[:space - 63] + "…")
            break
        space -= len(entry.text) + 1
        tail.append(entry.text)
    hidden = log[:len(log) - len(tail)]
    if hidden:
        tools = sum(entry.kind == "tool" for entry in hidden)
        header += f"\n… {tools} tools, {len(hidden) - tools} messages hidden"
    return "\n".join((header, *reversed(tail)))
