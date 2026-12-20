"""Discord receipt snapshots and atomic progress-header variants.

The link label is always the fixed word ``message``: Discord refuses a masked link whose label
holds an emoji or a URL and ignores backslash escapes inside labels, so user text there renders
as raw markdown. The excerpt sits after the link as plain text, where escaping works.
"""
import re
from collections.abc import Iterable
from dataclasses import dataclass, field
from typing import Optional

_URL = re.compile(r"https?://[^\s<>]+")
_MARKUP = "\\[]()`*_~|<"
_ATTACHMENT_KINDS = {"image": ("photo", "photos"), "video": ("video", "videos")}
_OTHER_KIND = ("file", "files")


@dataclass(frozen=True)
class MessagePreview:
    text: str
    url: str
    number: int = 0


def attachment_label(content_types: Iterable[Optional[str]]) -> str:
    """Describe attachments by MIME kind and count: ``photo``, ``3 photos``, ``2 videos``,
    ``file``. Anything not image/video is a file; mixed kinds collapse to ``N attachments``."""
    kinds = [_ATTACHMENT_KINDS.get((t or "").partition("/")[0], _OTHER_KIND) for t in content_types]
    if not kinds:
        return ""
    if len(set(kinds)) > 1:
        return f"{len(kinds)} attachments"
    one, many = kinds[0]
    return one if len(kinds) == 1 else f"{len(kinds)} {many}"


def preview_text(text: str, content_types: Iterable[Optional[str]]) -> str:
    """The caption, then `` · <attachments>`` when the message carries any."""
    return " · ".join(part for part in (text, attachment_label(content_types)) if part)


def excerpt(text: str, width: int) -> str:
    """Plain-text excerpt: markup characters escaped, URLs in ``<>`` so they stay clickable
    without unfurling an embed into the progress message."""
    value = " ".join(text.split())
    if len(value) > width:
        value = value[:width - 1] + "…"
    out, pos = [], 0
    for match in _URL.finditer(value):
        out += [_escape(value[pos:match.start()]), f"<{match.group()}>"]
        pos = match.end()
    return "".join(out) + _escape(value[pos:])


def _escape(value: str) -> str:
    return "".join("\\" + ch if ch in _MARKUP else ch for ch in value)


def _link(preview: MessagePreview) -> str:
    return f"[message](<{preview.url}>)"


def _quote(preview: MessagePreview, width: int) -> str:
    quoted = excerpt(preview.text, width)
    return f' "{quoted}"' if quoted else ""


@dataclass
class DiscordProgressHeader:
    messages: dict[str, MessagePreview] = field(default_factory=dict)
    active: list[str] = field(default_factory=list)
    compositor: object = None

    def remember(self, message, source, number=0):
        mid = str(message.id)
        text = preview_text(getattr(message, "content", "") or "", [
            getattr(a, "content_type", None) for a in getattr(message, "attachments", ())])
        channel = source.parent_chat_id if source.auto_thread_created else source.chat_id
        url = getattr(message, "jump_url", None) or (
            f"https://discord.com/channels/{source.guild_id or '@me'}/{channel}/{mid}")
        self.messages[mid] = MessagePreview(text, url, number)
        self.refresh()

    def attach(self, compositor, ids):
        self.compositor = compositor
        self.active = list(ids)
        compositor.reply_to = None
        self.refresh()

    def queued(self):
        groups = {}
        for mid, preview in self.messages.items():
            if mid not in self.active and preview.number:
                groups.setdefault(preview.number, []).append(mid)
        return list(groups.items())

    def refresh(self):
        c = self.compositor
        active = [self.messages[mid] for mid in self.active if mid in self.messages]
        if c is None or c.closed or not active:
            return
        first = active[0]
        more = f" +{len(self.active) - 1} more" if len(self.active) > 1 else ""
        queue = self.queued()
        variants = []
        for width in (25, 12, 4, 0):
            line = f"↪ **{_link(first)}**{_quote(first, 60)}{more}"
            if queue and width:
                entries = []
                for number, ids in queue[:3]:
                    preview = self.messages[ids[0]]
                    keycap = str(number) + "️⃣" if number < 10 else ("🔟" if number == 10 else "⏳")
                    entry = f"{keycap} {_link(preview)}{_quote(preview, width)}"
                    if len(ids) > 1:
                        entry += f" +{len(ids) - 1}"
                    entries.append(entry)
                if len(queue) > 3:
                    entries.append(f"+{len(queue) - 3} more")
                line += f"\nQueue - **{len(queue)}** - " + " | ".join(entries)
            variants.append(line)
        for width in (30, 8):
            variants.append(f"↪ **{_link(first)}**{_quote(first, width)}{more}")
        c.set_header(variants[0], compact=tuple(variants[1:]))

    def remove(self, ids):
        for mid in ids:
            self.messages.pop(mid, None)
        self.active = [mid for mid in self.active if mid not in ids]
        self.refresh()
