"""Single-message progress composition for editable messaging platforms.

The compositor owns exactly one temporary message for a turn. It never falls
back to a replacement send after the initial post because preserving one
message is more important than preserving every transient update. A timed-out
initial send is never repeated either: its single in-flight call is allowed to
report, and a late success is adopted as the owned message. One still in flight
when the turn's cleanup settles is deleted when it lands.
"""

from __future__ import annotations

import asyncio
import inspect
import logging
import re
import time
from collections import deque
from contextlib import suppress
from typing import Any, Callable, Deque, Optional

from gateway.platforms.base import SendResult

logger = logging.getLogger(__name__)
_late_deletes: set = set()  # strong refs for deletes of initial sends that landed after cleanup


_URL = re.compile(r"""<?https?://[^\s<>"'`]+>?""", re.I)
_MARKUP = re.compile(r"<https?://[^>\n]+>|`[\w.-]+`", re.I)


def discord_tool(name: str) -> str:
    return "`" + name.strip("`") + "`"


def discord_bridge_detail(tool: str, args: dict, detail: str) -> str:
    """Quote visible bridge targets without rewriting URLs or revealing hidden arguments."""
    names = args.get("names", [])
    if tool == "tool_call":
        calls = args.get("calls") or [args]
        names = [call.get("name") for call in calls if isinstance(call, dict)] if isinstance(calls, list) else []
    if isinstance(names, str):
        names = [names]
    if not isinstance(names, list):
        return detail
    targets = {name for name in names if isinstance(name, str) and re.fullmatch(r"[\w.-]+", name)}
    return re.sub(r"<https?://[^>]+>|`[^`]*`|[\w.-]+",
                  lambda m: discord_tool(m[0]) if m[0] in targets else m[0], detail, flags=re.I)


def discord_links(text: str) -> str:
    def wrap(match):
        token = match.group()
        if token.startswith("<") and token.endswith(">"):
            return token
        raw = token.strip("<>")
        url = raw
        if "?" not in url and "#" not in url:
            url = url.rstrip(".,;:")
        if url.endswith("**") and match.string.rfind("**", 0, match.start()) >= 0:
            url = url[:-2]
        for left, right in (("(", ")"), ("[", "]"), ("{", "}")):
            excess = url.count(right) - url.count(left)
            if excess > 0 and url.endswith(right):
                url = url[:-min(excess, len(url) - len(url.rstrip(right)))]
        return "<" + url + ">" + raw[len(url):]

    return _URL.sub(wrap, text)


def discord_clip(text: str, head: int, tail: int = 0) -> str:
    """Omit partial links and identifiers instead of leaking a URL fragment or breaking markup."""
    end = len(text) - tail
    for match in _MARKUP.finditer(text):
        if match.start() < head < match.end():
            head = match.start()
        if match.start() < end < match.end():
            end = match.end()
    return text[:head] + (" … " + text[end:] if tail else "…")


class ProgressCompositor:
    """Compose status and activity into one bounded, editable message."""

    EDIT_INTERVAL_SECONDS = 1.5
    DEFAULT_TEXT_LIMIT = 1936
    # Best-effort display must never stall worker admission or hold-expiry continuation.
    TRANSPORT_TIMEOUT_SECONDS = 2.0
    # Edits are idempotent, so a transport timeout is retried with backoff; only a run of
    # them (a transport that never answers) stops editing for the turn.
    MAX_CONSECUTIVE_EDIT_TIMEOUTS = 3
    # An initial send still in flight when cleanup settles: how long it may still land and be deleted.
    LATE_SEND_GRACE_SECONDS = 60.0

    def __init__(
        self,
        adapter: Any,
        chat_id: str,
        *,
        reply_to: Optional[str] = None,
        metadata: Optional[dict] = None,
        session_key: Optional[str] = None,
        generation: Optional[int] = None,
        clock: Callable[[], float] = time.monotonic,
        platform: Any = None,
    ) -> None:
        self.adapter = adapter
        self._platform = platform or getattr(adapter, "platform", None)
        self._discord = getattr(self._platform, "value", self._platform) == "discord"
        self.chat_id = chat_id
        self.reply_to = reply_to
        self.metadata = metadata
        self.session_key = session_key
        self.generation = generation
        self.message_id: Optional[str] = None
        self.closed: bool = False
        self.handed_off = False
        self.delivery_checks: list[asyncio.Future[bool]] = []
        self._start_attempted = False
        self._start_task: Optional["asyncio.Future[Optional[SendResult]]"] = None
        self._late_send: Optional["asyncio.Future[Any]"] = None
        self._late_text = ""
        self._edit_timeouts = 0
        self.header_variants: tuple[str, ...] = ()
        self.status_line: Optional[str] = None
        self.activity_items: Deque[str] = deque()
        self.activity_kinds: Deque[str] = deque()
        self.editing_disabled = False
        self.next_edit_after = 0.0
        self._clock = clock
        self.started_at = clock()
        self.pending_delegations: set[str] = set()
        self._dirty = False
        self._last_rendered = "⏳ Working…"
        self._backoff_seconds = 1.0
        self._len_fn, self._text_limit = self._resolve_limit()

    def _resolve_limit(self) -> tuple[Callable[[str], int], int]:
        len_fn: Callable[[str], int] = len
        raw_limit = int(getattr(self.adapter, "MAX_MESSAGE_LENGTH", 2000) or 2000)
        with suppress(Exception):
            len_fn = self.adapter.message_len_fn_for_chat(self.chat_id)
        with suppress(Exception):
            raw_limit = int(self.adapter.max_message_length_for_chat(self.chat_id) or raw_limit)
        # Formatting can inflate Markdown. Reserve a small transport margin on normal-size limits.
        margin = 64 if raw_limit > 128 else 0
        return len_fn, max(1, raw_limit - margin)

    async def start(self) -> Optional[SendResult]:
        """Post the sole temporary message. Failure disables progress for this turn."""
        if self.closed:
            return None
        # Concurrent handoff or an ambiguous timeout must never duplicate the initial send.
        if self._start_attempted:
            return SendResult(success=bool(self.message_id), message_id=self.message_id)
        self._start_attempted = True
        # Hygiene supplies the initial header without posting a second temporary message.
        initial_text = self._fit_render()
        send = asyncio.ensure_future(self.adapter.send(
            self.chat_id,
            initial_text,
            reply_to=self.reply_to,
            metadata=self.metadata,
        ))
        try:
            done, _ = await asyncio.wait({send}, timeout=self.TRANSPORT_TIMEOUT_SECONDS)
        except asyncio.CancelledError:
            self.editing_disabled = True
            self._hand_off_late_send(send, initial_text)
            raise
        if not done:
            # The send may already have created the message; cancelling would orphan it with no
            # recorded id. Never retry it: let this one call report, then adopt (or settle() cancels).
            self.editing_disabled = True
            self._hand_off_late_send(send, initial_text)
            return SendResult(success=False, error="initial send timed out")
        try:
            result = send.result()
        except Exception as exc:
            logger.debug("Progress compositor initial send failed: %s", type(exc).__name__)
            self.editing_disabled = True
            return SendResult(success=False, error=str(exc))
        if getattr(result, "success", False) and getattr(result, "message_id", None):
            self._adopt_message_id(result.message_id)
            self._last_rendered = initial_text
            self._dirty = self._fit_render() != initial_text
        else:
            self.editing_disabled = True
        return result

    def _adopt_message_id(self, message_id):
        self.message_id = str(message_id)
        if self.pending_delegations:
            from gateway.delegation_progress import track_launch
            track_launch(self)

    def _hand_off_late_send(self, send: "asyncio.Future[Any]", text: str) -> None:
        self._late_send, self._late_text = send, text
        send.add_done_callback(self._adopt_late_send)

    def _adopt_late_send(self, send: "asyncio.Future[Any]") -> None:
        if send.cancelled() or send.exception() is not None:
            return
        result = send.result()
        if not (getattr(result, "success", False) and getattr(result, "message_id", None)):
            return
        self._adopt_message_id(result.message_id)
        self._last_rendered = self._late_text
        if not self.closed:
            self.editing_disabled = False
            self._dirty = True

    def start_nowait(self) -> None:
        """Post the temporary message concurrently; display setup never gates the turn it describes."""
        if self._start_task is None and not self._start_attempted and not self.closed:
            self._start_task = asyncio.ensure_future(self.start())

    async def settle(self) -> None:
        """Wait out an in-flight initial send so its ID is known, then freeze the message.

        The send is already bounded by ``TRANSPORT_TIMEOUT_SECONDS``; the caller's own cancellation
        still propagates."""
        task = self._start_task
        if task is not None and not task.done():
            await asyncio.wait([task], timeout=self.TRANSPORT_TIMEOUT_SECONDS + 1.0)
        # A timed-out send may still report the message id that cleanup has to delete.
        late = self._late_send
        if late is not None and not late.done():
            await asyncio.wait([late], timeout=self.TRANSPORT_TIMEOUT_SECONDS + 1.0)
            if not late.done():
                # Cancelling now could strand a message Discord already created with no id to delete
                # (cleanup is the only caller): give it a longer bound and delete it if it lands.
                task = asyncio.ensure_future(self._delete_when_landed(late))
                _late_deletes.add(task)
                task.add_done_callback(_late_deletes.discard)
        self.closed = True

    async def _delete_when_landed(self, send: "asyncio.Future[Any]") -> None:
        try:
            result = await asyncio.wait_for(send, self.LATE_SEND_GRACE_SECONDS)  # cancels it on timeout
            message_id = getattr(result, "message_id", None)
            if getattr(result, "success", False) and message_id and not self.pending_delegations:
                await asyncio.wait_for(self.adapter.delete_message(self.chat_id, str(message_id)), 10.0)
        except Exception as exc:  # health: allow BLE001 -- best-effort cleanup of a late temporary message
            logger.warning("Late progress message cleanup failed chat=%s category=%s",
                           self.chat_id, type(exc).__name__)

    def successor(self) -> ProgressCompositor:
        """Transfer the known message to fresh state; the previous turn can never edit it again."""
        self.closed = True
        self.handed_off = True
        successor = ProgressCompositor(
            self.adapter, self.chat_id, reply_to=self.reply_to, metadata=self.metadata,
            session_key=self.session_key, clock=self._clock, platform=self._platform,
        )
        successor.delivery_checks = self.delivery_checks
        successor.next_edit_after = self.next_edit_after
        successor.message_id = self.message_id
        successor._start_attempted = True
        successor._last_rendered = self._last_rendered
        successor.publish_status("\u23f3 Working\u2026")
        return successor

    def set_header(self, text: str, *, compact: tuple[str, ...] = ()) -> None:
        """Publish atomic header variants, ordered from full to smallest."""
        variants = (text, *compact) if text else ()
        if self._discord:
            variants = tuple(discord_links(value) for value in variants)
        if variants != self.header_variants:
            self.header_variants = variants
            self._dirty = True

    def publish_activity(self, text: Any, kind: str = "message") -> None:
        value = str(text or "").strip()
        if self._discord:
            value = discord_links(value)
        if value:
            self.activity_items.append(value)
            self.activity_kinds.append("tool" if kind == "tool" else "message")
            self._dirty = True

    def publish_status(self, text: Any) -> None:
        value = str(text or "").strip()
        if self._discord:
            value = discord_links(value)
        if value:
            self.status_line = value
            self._dirty = True

    def absorb(self, raw: Any) -> None:
        """Fold the gateway progress-bus item into compositor state."""
        if isinstance(raw, tuple) and raw:
            kind = raw[0]
            if kind == "__reset__":
                # A final-stream boundary must not create a second progress bubble.
                return
            if kind == "__status__" and len(raw) > 1:
                self.publish_status(raw[1])
                return
            if kind == "__interim__" and len(raw) > 1:
                self.publish_activity(raw[1])
                return
            if kind == "__steer__" and len(raw) > 1:
                # A steer is an ordered activity boundary, not a replaceable status line.
                self.publish_activity(raw[1])
                return
            if kind == "__tool__" and len(raw) > 1:
                self.publish_activity(raw[1], kind="tool")
                return
            if kind == "__dedup__" and len(raw) == 3:
                _, base, count = raw
                # Legacy producers can still emit summaries; never rewrite prior events.
                self.publish_activity(f"{base} (×{count + 1})")
                return
        self.publish_activity(raw)

    def _formatted_len(self, text: str) -> int:
        formatted = self.adapter.format_message(text)
        return self._len_fn(formatted)

    @staticmethod
    def _compose(header: str, activities: list[str]) -> str:
        return header + ("\n\n" + "\n".join(activities) if activities else "")

    def _fit_prefix(self, text: str, *, suffix: str = "", limit: Optional[int] = None) -> str:
        """Bound a display-only prefix using the adapter's formatted length."""
        budget = self._text_limit if limit is None else limit
        lo, hi, best = 0, len(text), ""
        while lo <= hi:
            mid = (lo + hi) // 2
            prefix = discord_clip(text, mid) if self._discord and mid < len(text) else text[:mid]
            candidate = prefix + suffix
            if self._formatted_len(candidate) <= budget:
                best = candidate
                lo = mid + 1
            else:
                hi = mid - 1
        return best

    def _header(self, hidden_tools: int, hidden_messages: int, *, reserve: int = 0) -> str:
        status = self.status_line or "⏳ Working…"
        summary = (
            f" · hidden: {hidden_tools} tools / {hidden_messages} messages"
            if hidden_tools or hidden_messages else ""
        )
        # Preserve the omission counts before a pathological status. Tiny budgets
        # cannot show the whole summary; even that fallback must respect formatting.
        summary_length = self._formatted_len(summary)
        budget = max(self._text_limit - reserve, min(summary_length, self._text_limit))
        if summary_length > budget:
            return self._fit_prefix(summary.lstrip(" ·"), limit=budget)
        return self._fit_prefix(status, suffix=summary, limit=budget).lstrip(" ·")

    def _fit_render(self) -> str:
        """Reserve space for a whole header; never clip platform-supplied markup."""
        if not self.header_variants:
            return self._fit_body()
        body = self._fit_body()
        reserve = min(160, self._text_limit // 4, self._formatted_len(body))
        header = next((value for value in self.header_variants
                       if self._formatted_len(value + "\n") + reserve <= self._text_limit), "")
        if not header:
            return body
        limit = self._text_limit
        try:
            self._text_limit -= self._formatted_len(header + "\n")
            body = self._fit_body()
        finally:
            self._text_limit = limit
        return header + "\n" + body

    def _fit_body(self) -> str:
        """Render the newest suffix without changing the canonical log or status."""
        activities = list(self.activity_items)
        rendered = self._compose(self.status_line or "⏳ Working…", activities)
        if self._formatted_len(rendered) <= self._text_limit:
            return rendered
        if not activities:
            return self._header(0, 0)

        hidden_tools = sum(kind == "tool" for kind in self.activity_kinds)
        hidden_messages = len(activities) - hidden_tools
        # Leave room for the newest activity when a status itself is oversized.
        reserve = min(self._text_limit // 2, self._formatted_len("\n\n" + activities[-1]))
        visible: list[str] = []
        best = ""
        for index in range(len(activities) - 1, -1, -1):
            if self.activity_kinds[index] == "tool":
                hidden_tools -= 1
            else:
                hidden_messages -= 1
            visible.insert(0, activities[index])
            header = self._header(hidden_tools, hidden_messages, reserve=reserve)
            candidate = self._compose(header, visible)
            if self._formatted_len(candidate) <= self._text_limit:
                best = candidate
                continue
            if best:
                return best

            # Only the newest entry may be partially displayed. It is not hidden
            # while any of its text is visible; earlier entries remain whole omissions.
            original = activities[-1]
            lo, hi = 1, len(original)
            while lo <= hi:
                mid = (lo + hi) // 2
                # Keep the tool/target at the beginning as well as useful trailing flags/details.
                head_len, tail_len = (mid + 1) // 2, mid // 2
                clipped = (original[:head_len] + " … " + (original[-tail_len:] if tail_len else "")) if mid < len(original) else original
                if self._discord and mid < len(original):
                    clipped = discord_clip(original, head_len, tail_len)
                candidate = self._compose(header, [clipped])
                if header and self._formatted_len(candidate) <= self._text_limit:
                    best = candidate
                    lo = mid + 1
                else:
                    hi = mid - 1
            if best:
                return best
            # Not even one character fits: all entries are entirely hidden.
            return self._header(
                sum(kind == "tool" for kind in self.activity_kinds),
                len(activities) - sum(kind == "tool" for kind in self.activity_kinds),
            )
        return best

    async def flush(self, *, force: bool = False) -> Optional[bool]:
        """Edit the owned message once; retryable failures retain the latest desired state."""
        if self.closed:
            return None
        if self.editing_disabled or not self.message_id or not self._dirty:
            return False
        now = self._clock()
        if not force and now < self.next_edit_after:
            return False
        rendered = self._fit_render()
        if rendered == self._last_rendered:
            self._dirty = False
            return True
        kwargs = {
            "chat_id": self.chat_id,
            "message_id": self.message_id,
            "content": rendered,
        }
        try:
            params = inspect.signature(self.adapter.edit_message).parameters.values()
            accepts_metadata = any(
                param.kind is inspect.Parameter.VAR_KEYWORD or param.name == "metadata"
                for param in params
            )
        except (TypeError, ValueError):
            accepts_metadata = False
        if self.metadata and accepts_metadata:
            kwargs["metadata"] = self.metadata
        try:
            # A timeout cancels the call inline; continuation never waits on an orphan edit.
            async with asyncio.timeout(self.TRANSPORT_TIMEOUT_SECONDS):
                result = await self.adapter.edit_message(**kwargs)
        except TimeoutError:
            self._edit_timeouts += 1
            if self._edit_timeouts >= self.MAX_CONSECUTIVE_EDIT_TIMEOUTS:
                self.editing_disabled = True
            else:
                self.next_edit_after = now + self._backoff_seconds
                self._backoff_seconds = min(self._backoff_seconds * 2.0, 30.0)
            return False
        except Exception as exc:
            logger.debug(
                "Progress compositor edit exception platform=%s chat=%s message=%s session=%s generation=%s category=%s",
                getattr(self.adapter, "name", "unknown"), self.chat_id, self.message_id,
                self.session_key, self.generation, type(exc).__name__,
            )
            self.editing_disabled = True
            return False
        self._edit_timeouts = 0
        if getattr(result, "success", False):
            self._last_rendered = rendered
            # State published while this edit was in flight still needs its own edit.
            self._dirty = self._fit_render() != rendered
            self._backoff_seconds = 1.0
            self.next_edit_after = now + self.EDIT_INTERVAL_SECONDS
            return True
        if getattr(result, "retryable", False) or getattr(result, "retry_after", None) is not None:
            retry_after = getattr(result, "retry_after", None)
            delay = max(0.0, float(retry_after)) if retry_after is not None else self._backoff_seconds
            self.next_edit_after = now + min(delay, 30.0)
            self._backoff_seconds = min(self._backoff_seconds * 2.0, 30.0)
            return False
        self.editing_disabled = True
        logger.debug(
            "Progress compositor disabled platform=%s chat=%s message=%s session=%s generation=%s category=%s",
            getattr(self.adapter, "name", "unknown"), self.chat_id, self.message_id,
            self.session_key, self.generation, getattr(result, "error_kind", None) or "permanent",
        )
        return False
