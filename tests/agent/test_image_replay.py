"""Turns rebuilt from the session DB re-attach the newest retained user images (agent/image_replay.py)."""

import base64
import json
import random
from copy import deepcopy
from io import BytesIO
from pathlib import Path

import pytest
from PIL import Image

from agent.anthropic_message_convert import convert_messages_to_anthropic
from agent.context_compressor import evict_stale_outbound_tool_images
from agent.image_routing import build_native_content_parts
from session_rules.turns import _durable_content
from agent.turn_context import build_api_messages
from gateway.session_ingress_media import capture_native_media
from tests.fixtures.storage_read import conversation
from tests.fixtures.storage_seed import seed_messages, seed_session
from tests.gateway.fixtures.storage_handles import close_storage_handles, storage_handle

_PNG = bytes.fromhex(
    "89504e470d0a1a0a0000000d49484452000000010000000108060000001f15c48900"
    "00000d49444154789c6360606060000000050001a5f645400000000049454e44ae426082"
)


class _Agent:
    api_mode = "chat_completions"
    provider, model = "custom", "fake-vision"
    ephemeral_system_prompt = None
    _compression_warning = None
    _current_turn_timestamp = 10_000.0

    @staticmethod
    def _copy_reasoning_content_for_api(_source, _target):
        return None

    @staticmethod
    def _should_sanitize_tool_calls():
        return False


def _config(**vision):
    from hermes_constants import get_hermes_home  # sandboxed per test by conftest
    cfg = {"agent": {"image_input_mode": vision.pop("mode", "native")}, "vision": vision}
    (get_hermes_home() / "config.yaml").write_text(json.dumps(cfg), encoding="utf-8")  # JSON is valid YAML


def _live_turn(tmp_path, name, text, data=_PNG):
    """A native user turn exactly as the CLI/gateway/API server build it: bytes retained under
    native-inputs, then ``build_native_content_parts`` on the retained path."""
    staged = tmp_path / name
    staged.write_bytes(data)
    path = capture_native_media([staged])[0]["path"]
    parts, skipped = build_native_content_parts(text, [path])
    assert not skipped
    return {"role": "user", "content": parts}, Path(path)


def _rebuilt_request(tmp_path, live_turns):
    """Persist ``live_turns`` through the DB projection, reload as the API server does, send a follow-up."""
    db = storage_handle(tmp_path)
    seed_session(db, "s", "api_server")
    for i, turn in enumerate(live_turns):
        seed_messages(db, "s", {"role": "user", "content": _durable_content(turn["content"]), "timestamp": 1000.0 + 2 * i})
        seed_messages(db, "s", {"role": "assistant", "content": f"reply {i}", "timestamp": 1001.0 + 2 * i})
    history = conversation(db, "s") + [{"role": "user", "content": "and the expiry date?"}]
    request, _ = build_api_messages(
        _Agent(), history, current_turn_user_idx=len(history) - 1,
        ext_prefetch_cache="", plugin_user_context="", moa_config=None, active_system_prompt="")
    return [m for m in request if m["role"] == "user"]


def test_oversized_native_photos_replay_with_orientation_and_alpha(tmp_path):
    _config()
    photo = Image.new("RGB", (3000, 1800), "red")
    photo.paste("blue", (1500, 0, 3000, 1800))
    exif = photo.getexif()
    exif[274] = 6
    photo_path = tmp_path / "meal.jpg"
    photo.save(photo_path, exif=exif)
    palette = Image.new("P", (2000, 1000))
    palette.putpalette([255, 0, 0, 0, 0, 255] + [0] * 762)
    palette.paste(1, (0, 0, 1000, 1000))
    transparent = tmp_path / "transparent.png"
    palette.save(transparent, transparency=0)
    opaque = tmp_path / "opaque.png"
    palette.save(opaque, transparency=2)
    rgba = tmp_path / "rgba.png"
    Image.new("RGBA", (2000, 1000), (255, 0, 0, 255)).save(rgba)
    bad = tmp_path / "corrupt.jpg"
    bad.write_bytes(b"\xff\xd8broken")

    originals = [photo_path, transparent, opaque, rgba, bad]
    before = [path.read_bytes() for path in originals]
    retained = capture_native_media(originals)
    parts, skipped = build_native_content_parts("meal", [ref["path"] for ref in retained])
    assert skipped == [retained[-1]["path"]]
    urls = [part["image_url"]["url"] for part in parts[1:]]
    sent = [Image.open(BytesIO(base64.b64decode(url.split(",", 1)[1]))) for url in urls]
    assert [image.format for image in sent] == ["JPEG", "PNG", "JPEG", "JPEG"]
    assert all(max(image.size) <= 1568 for image in sent)
    rotated, overlay, *_ = sent
    assert rotated.height > rotated.width and 274 not in rotated.getexif()
    assert rotated.getpixel((100, 100))[0] > 200
    assert rotated.getpixel((100, rotated.height - 100))[2] > 200
    assert overlay.convert("RGBA").getchannel("A").getextrema() == (0, 255)
    assert [path.read_bytes() for path in originals] == before
    users = _rebuilt_request(tmp_path, [{"role": "user", "content": parts}])
    assert users[0]["content"] == parts


def test_user_images_retire_in_both_send_passes_and_resends_are_fresh(tmp_path):
    image = Image.frombytes("RGB", (1100, 800), random.Random(587).randbytes(1100 * 800 * 3))
    buf = BytesIO()
    image.save(buf, format="PNG")
    live, _ = _live_turn(tmp_path, "detailed.png", "meal", data=buf.getvalue())
    history: list[dict] = [message for n in range(4) for message in (
        {**live, "message_uid": f"photo-{n}"}, {"role": "assistant", "content": f"meal {n}"})]
    wire = deepcopy(history)
    retired: set[str] = set()
    evict_stale_outbound_tool_images(wire, retired)
    assert wire[0]["content"][1]["text"] == "[image removed to save context]"
    assert wire[-2] == history[-2]
    assert sum(len(part["image_url"]["url"]) for row in wire if row["role"] == "user"
               for part in row["content"] if part["type"] == "image_url") <= 8_000_000
    _, direct = convert_messages_to_anthropic(history)
    _, after_both = convert_messages_to_anthropic(wire)
    assert direct == after_both
    assert sum(len(block["source"]["data"]) for row in direct for block in row["content"]
               if block["type"] == "image") <= 8_000_000

    sparse = deepcopy(wire)
    sparse[0] = deepcopy(history[0])
    for row in sparse[1:]:
        if row["role"] == "user":
            row["content"] = "the older upload left the replay window"
    sparse.append({**live, "message_uid": "fresh-send"})
    evict_stale_outbound_tool_images(sparse, retired)
    assert sparse[0]["content"][1]["text"] == "[image removed to save context]"
    assert sparse[-1]["content"] == live["content"]


def test_replay_window_is_resolved_once_per_turn(tmp_path):
    """Every request of one turn (each tool-loop iteration) sends the same bytes, even if the config
    changes mid-turn; the next turn picks the change up."""
    _config()
    live, _ = _live_turn(tmp_path, "label.png", "What is on this label?")
    db = storage_handle(tmp_path)
    seed_session(db, "s", "api_server")
    seed_messages(db, "s", {"role": "user", "content": _durable_content(live["content"]), "timestamp": 1000.0})
    seed_messages(db, "s", {"role": "assistant", "content": "reply", "timestamp": 1001.0})
    history = conversation(db, "s") + [{"role": "user", "content": "and the expiry date?"}]
    agent = _Agent()

    def first_user_row():
        request, _ = build_api_messages(
            agent, history, current_turn_user_idx=len(history) - 1,
            ext_prefetch_cache="", plugin_user_context="", moa_config=None, active_system_prompt="")
        return next(m for m in request if m["role"] == "user")["content"]

    assert first_user_row() == live["content"]
    _config(mode="text")
    assert first_user_row() == live["content"]  # same turn: unchanged wire bytes
    agent._current_turn_timestamp += 60  # next turn
    assert isinstance(first_user_row(), str)


@pytest.mark.parametrize("mode,replayed", [("native", True), ("text", False)])
def test_rebuilt_turn_resends_the_image_byte_identical_only_for_native_input(tmp_path, mode, replayed):
    _config(mode=mode)
    live, _ = _live_turn(tmp_path, "label.png", "What is on this label?")

    users = _rebuilt_request(tmp_path, [live])

    assert users[-1]["content"] == "and the expiry date?"
    if replayed:
        # Same bytes as the request that first sent it: the prompt-cache prefix holds.
        assert users[0]["content"] == live["content"]
    else:
        assert isinstance(users[0]["content"], str) and users[0]["content"].endswith("\n[screenshot]")


def test_replay_window_skips_untrusted_bytes_and_typed_markers(tmp_path):
    _config(replay_recent_images=2)
    oldest, _ = _live_turn(tmp_path, "oldest.png", "first photo")
    older, _ = _live_turn(tmp_path, "older.png", "second photo")
    typed = {"role": "user", "content": "I literally typed\n[screenshot]"}  # no attachment hint: never paired
    changed, changed_path = _live_turn(tmp_path, "changed.png", "third photo", data=_PNG + b"\x00")
    newest, _ = _live_turn(tmp_path, "new.png", "fourth photo")
    changed_path.write_bytes(b"tampered")  # retained bytes no longer match their digest

    users = _rebuilt_request(tmp_path, [oldest, older, typed, changed, newest])

    assert users[4]["content"] == newest["content"]
    assert users[3]["content"].endswith("\n[screenshot]")  # tampered bytes are never replayed
    assert users[2]["content"] == "I literally typed\n[screenshot]"
    # The tampered image still holds its window slot: a swept or changed file never pulls an
    # older image back in (that would rewrite an earlier row of the cached prefix).
    assert users[1]["content"].endswith("\n[screenshot]")
    assert users[0]["content"].endswith("\n[screenshot]")  # outside the 2-image window


def test_replay_keeps_part_order_and_appended_turn_context(tmp_path):
    """Turn-time memory/hook context lands after the image (``_append_multimodal_context``); the
    rebuilt row still carries the image in place (the reload scrubs the memory fence itself)."""
    from agent.turn_context import _append_multimodal_context

    _config()
    live, _ = _live_turn(tmp_path, "label.png", "What is on this label?")
    _append_multimodal_context(_Agent(), live, "recalled memory", "plugin hook context", preflight_compressed=False)
    assert live["content"][-1]["type"] == "text"

    rebuilt = _rebuilt_request(tmp_path, [live])[0]["content"]
    assert rebuilt[:2] == live["content"][:2]
    assert rebuilt[2]["type"] == "text" and rebuilt[2]["text"].endswith("plugin hook context")


@pytest.mark.parametrize("parts", [
    [{"type": "image_url", "image_url": {"url": "IMG"}}, {"type": "text", "text": "what is this?"}],
    [{"type": "text", "text": "what is this?"}, {"type": "image_url", "image_url": {"url": "IMG", "detail": "low"}}],
], ids=["image-first", "detail-low"])
def test_api_server_image_replays_with_its_position_and_detail(tmp_path, parts):
    """API callers send the image first or pick ``detail``; the API ingress (commit + restore) row
    rebuilt from the DB replays the same parts."""
    import base64

    from gateway.session_api_media import commit_api_images, restore_api_images

    _config()
    url = "data:image/png;base64," + base64.b64encode(_PNG).decode()
    parts = [{**p, "image_url": {**p["image_url"], "url": url}} if p["type"] == "image_url" else p for p in parts]
    live = {"role": "user", "content": restore_api_images(parts, commit_api_images(parts))}

    assert _rebuilt_request(tmp_path, [live])[0]["content"] == live["content"]


def test_growing_session_drops_replayed_images_in_sticky_batches(tmp_path):
    """Ten single-image turns, keep=3, one request per turn through ``build_api_messages``: earlier
    rows change at most once per batch of ``keep`` new images, and a dropped image never returns."""
    _config(replay_recent_images=3)
    db = storage_handle(tmp_path)
    seed_session(db, "s", "api_server")
    previous, dropped, rewrites = [], set(), 0
    for n in range(10):
        live, _ = _live_turn(tmp_path, f"p{n}.png", f"photo {n}", data=_PNG + bytes([n]))
        seed_messages(db, "s", {"role": "user", "content": _durable_content(live["content"]), "timestamp": 1000.0 + 2 * n})
        seed_messages(db, "s", {"role": "assistant", "content": f"reply {n}", "timestamp": 1001.0 + 2 * n})
        history = conversation(db, "s") + [{"role": "user", "content": "and now?"}]
        request, _ = build_api_messages(
            _Agent(), history, current_turn_user_idx=len(history) - 1,
            ext_prefetch_cache="", plugin_user_context="", moa_config=None, active_system_prompt="")
        rows = [m["content"] for m in request if m["role"] == "user"][:-1]
        rewrites += any(old != new for old, new in zip(previous, rows))
        replayed = {i for i, row in enumerate(rows) if isinstance(row, list)}
        assert not dropped & replayed
        dropped |= set(range(len(rows))) - replayed
        assert len(replayed) >= min(3, len(rows))
        previous = rows
    assert rewrites <= -(-10 // 3)


def test_native_compatibility_encoding_and_storage_failure(tmp_path, monkeypatch):
    photo = tmp_path / "print.tiff"
    Image.new("CMYK", (2500, 500)).save(photo)
    parts, skipped = build_native_content_parts("print", [str(photo)])
    assert not skipped
    assert parts[1]["image_url"]["url"].startswith("data:image/png;base64,")

    def unavailable(image):
        raise OSError("storage unavailable")

    monkeypatch.setattr("agent.image_routing._retain_normalized_image", unavailable)
    jpeg = tmp_path / "large.jpg"
    Image.new("RGB", (2500, 500)).save(jpeg)
    parts, skipped = build_native_content_parts("photo", [str(jpeg)])
    assert skipped == [str(jpeg)]
    assert not any(part["type"] == "image_url" for part in parts)
