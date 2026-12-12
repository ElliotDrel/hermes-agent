"""The API turn payload rules: the bytes an inline ``data:`` image URL carries, and what a settled API admission's stored payload keeps, which the store applies inside its compaction write.

Standard library only.
"""

from __future__ import annotations

import base64
import hashlib
import re
from pathlib import PurePath


MIME_EXT = {'image/png': '.png', 'image/jpeg': '.jpg', 'image/gif': '.gif', 'image/webp': '.webp'}
# A settled admission's inline ``data:`` image is replaced by this reference to its committed bytes.
RETAINED = 'hermes-retained:'


_NORMALIZED_IMAGE_NAME = re.compile(r"api_[0-9a-f]{32}_[0-9a-f]{64}\.(jpg|png)")


def normalized_image_name(source_digest: str, normalized_digest: str, mime: str) -> str:
    return f"api_{normalized_digest[:32]}_{source_digest}{MIME_EXT[mime]}"


def is_normalized_image_name(name: str, digest: str) -> bool:
    return (name[4:36] == digest[:32] and _NORMALIZED_IMAGE_NAME.fullmatch(name) is not None
            or is_native_image_name(name, digest))


def is_native_image_name(name: str, digest: str) -> bool:
    return len(digest) == 64 and name in (f"native_{digest[:32]}.jpg", f"native_{digest[:32]}.png")


def data_url_bytes(url):
    """``(mime, bytes)`` for a committable ``data:image/...;base64,`` URL, else ``None``."""
    header, _, encoded = url.partition(',')
    mime = header[len('data:'):].split(';', 1)[0].strip().lower()
    if not url.lower().startswith('data:') or mime not in MIME_EXT or ';base64' not in header.lower():
        return None
    try:
        return mime, base64.b64decode(encoded, validate=True)
    except ValueError:
        return None


def _compacted(content, media):
    """``content`` with every committed inline image reduced to its digest, or ``None`` when
    nothing changes. Only bytes this admission committed are compacted (same order as capture)."""
    if not isinstance(content, list) or not media:
        return None
    references, parts, changed = iter(media), [], False
    for part in content:
        url = (part.get('image_url') or {}).get('url', '') if isinstance(part, dict) and part.get('type') == 'image_url' else ''
        decoded = data_url_bytes(url) if url else None
        reference = next(references, None) if decoded is not None else None
        if decoded is not None and reference is not None:
            _, raw = decoded
            original_digest = hashlib.sha256(raw).hexdigest()
            digest = reference['sha256']
            path = PurePath(reference.get('path') or '')
            normalized_source = (
                path.parent.name == digest
                and is_normalized_image_name(path.name, digest)
                and path.stem.endswith(f'_{original_digest}')
            )
            if normalized_source or original_digest == digest:
                part = {**part, 'image_url': {**part['image_url'], 'url': RETAINED + digest}}
                changed = True
        parts.append(part)
    return parts if changed else None


def compacted_api_payload(payload, request_id):
    """A TERMINAL API admission's stored payload without what it no longer needs, or ``None`` when
    nothing changes:

    - The redundant base64 copy of committed images in ``text``: the bytes stay in content-addressed
      ``native-inputs`` (held by ``api_turn_v1.media`` as history context).
    - The caller-supplied ``api_turn_v1.history`` (every turn carries the whole conversation, inline
      images included, so a session's ledger grew quadratically). Execution read it; a terminal row
      is read only by exact-retry projections. Responses rows keep it: their terminal replay rebuilds
      the ``previous_response_id`` snapshot from it."""
    data = payload['api_turn_v1']
    text = _compacted(payload.get('text'), data.get('media'))
    drop = isinstance(data.get('history'), list) and not request_id.startswith('responses:')
    if text is None and not drop:
        return None
    return {**payload, 'text': payload.get('text') if text is None else text,
            'api_turn_v1': {**data, 'history': None} if drop else data}
