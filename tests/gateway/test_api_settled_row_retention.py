"""A settled API admission row keeps only what exact-retry projections read."""
import base64
import json
from io import BytesIO

from PIL import Image

import pytest

from gateway.session_api_media import compact_settled_api_payloads, rehydrate_api_images, restore_api_images
from gateway.session_api_turn import admit_api_turn, recover_api_turns
from gateway.session_persistence import authority_persistence
from tests.fixtures.storage_holder import raw_holder


HISTORY = [{'role': 'user', 'content': 'earlier ' + 'x' * 4096}, {'role': 'assistant', 'content': 'reply'}]


def _image(header):
    photo = BytesIO()
    Image.new("RGB", (2400, 1600), "red").save(photo, format="PNG")
    return [{'type': 'text', 'text': 'what is this?'},
            {'type': 'image_url', 'image_url': {'url': header + base64.b64encode(photo.getvalue()).decode()}}]


def _stored(owner, admission_id):
    with raw_holder(owner.persistence)._read_ctx() as conn:
        return json.loads(conn.execute('SELECT payload_json FROM session_admissions WHERE admission_id=?',
                                       (admission_id,)).fetchone()[0])


# (case, request id, message, history, startup sweep instead of the per-row pass, check(stored payload))
CASES = [
    ('mixed-case-image', 'chat:k1', _image('DATA:IMAGE/PNG;BASE64,'), [], False,
     lambda p: p['text'][1]['image_url']['url'].startswith('hermes-retained:')),
    ('chat-history', 'chat:k2', 'next', HISTORY, False, lambda p: p['api_turn_v1']['history'] is None),
    ('runs-history-after-crash', 'run_k3', 'next', HISTORY, True, lambda p: p['api_turn_v1']['history'] is None),
    # Responses terminal replay rebuilds the chained snapshot from the row's history: it stays.
    ('responses-history-kept', 'responses:s:k4', 'next', HISTORY, False,
     lambda p: p['api_turn_v1']['history'] == HISTORY),
]


@pytest.mark.parametrize('case,request_id,message,history,sweep,check', CASES, ids=[c[0] for c in CASES])
def test_settled_api_rows_drop_what_no_terminal_reader_needs(api, owner, case, request_id, message, history,
                                                             sweep, check):
    kwargs = dict(session_id='s-' + case, request_id=request_id, user_message=message, conversation_history=history)
    _, _, row = admit_api_turn(api, **kwargs)
    started = owner.persistence.admissions.claim(epoch=owner.epoch, session_id=row['target_session_id'])
    owner.persistence.admissions.settle(epoch=owner.epoch, admission_id=row['admission_id'],
                                        generation=started.generation, outcome='completed')
    if sweep:
        recover_api_turns(api)
    else:
        compact_settled_api_payloads(authority_persistence(owner), row['admission_id'])
    assert check(_stored(owner, row['admission_id'])), _stored(owner, row['admission_id'])
    if case == 'mixed-case-image':
        stored = _stored(owner, row['admission_id'])
        media = stored['api_turn_v1']['media']
        replayed = rehydrate_api_images(stored['text'], media)[1]['image_url']['url']
        assert replayed == restore_api_images(message, media)[1]['image_url']['url']
        with Image.open(BytesIO(base64.b64decode(replayed.split(',', 1)[1]))) as photo:
            assert photo.format == 'JPEG' and max(photo.size) <= 1568
    # The digest is untouched: an exact retry still returns the settled admission.
    retry = admit_api_turn(api, **kwargs)[2]
    assert retry['admission_id'] == row['admission_id'] and retry['status'] == 'terminal'


def test_missing_api_media_reference_keeps_the_caption_and_reports_the_omission():
    message = _image("data:image/png;base64,")
    parts = restore_api_images(message, [])
    assert parts[0] == message[0]
    assert parts[1]["type"] == "text" and parts[1]["text"]
    assert message[1]["type"] == "image_url"
