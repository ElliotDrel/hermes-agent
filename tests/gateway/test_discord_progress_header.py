"""Standalone Discord progress follows receipt batches through queue and handoff."""
import asyncio
import re
import time
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from gateway.platforms.base import SendResult
from plugins.platforms.discord.progress_header import DiscordProgressHeader
from tests.gateway.test_discord_receipt_reactions import Board, _adapter, _event


def setup(monkeypatch):
    monkeypatch.setattr('hermes_cli.config.read_raw_config_readonly', lambda: {
        'display': {'platforms': {'discord': {'progress_compositor': 'single_message'}}}})
    board = Board()
    adapter = _adapter(board)
    adapter.send = AsyncMock(return_value=SendResult(success=True, message_id='working'))
    adapter.edit_message = AsyncMock(return_value=SendResult(success=True))
    return adapter, board


def receive(adapter, board, tmp_path, mid, text):
    event = _event(adapter, board, tmp_path, mid, text)
    event.raw_message.content = text
    event.raw_message.jump_url = f'https://discord.com/channels/10/20/{mid}'
    event.raw_message.attachments = []
    adapter._acknowledge_receipt(event.raw_message, event.source)
    return event


@pytest.mark.asyncio
async def test_standalone_header_queue_merge_drop_and_handoff(monkeypatch, tmp_path):
    from gateway.session_ingress_burst import _flush
    adapter, board = setup(monkeypatch)
    adapter._shared_runtime_owns_input = lambda event: True  # the busy-burst holder groups queued messages
    first = receive(adapter, board, tmp_path, 100, 'First  task\nplease')
    key = adapter._event_session_key(first)
    c = adapter.take_receipt_progress(key, 1, ['100'])
    await c._start_task
    assert adapter.send.call_args.kwargs.get('reply_to') is None
    assert c._fit_render() == ('↪ **[message](<https://discord.com/channels/10/20/100>)** "First task please"'
                               '\n⏳ Working…')
    adapter._active_sessions[key] = asyncio.Event()
    second = receive(adapter, board, tmp_path, 101, 'Second task')
    receive(adapter, board, tmp_path, 102, 'extra detail')
    _flush(adapter, key, adapter._shared_bursts[key])
    receive(adapter, board, tmp_path, 103, 'Third task')
    assert ('Queue - **2** - 1️⃣ [message](<https://discord.com/channels/10/20/101>) "Second task" +1 | 2️⃣'
            in c._fit_render())
    await c.flush(force=True)
    assert adapter.send.await_count == 1
    assert adapter.edit_message.call_args.kwargs['content'] == c._fit_render()
    await adapter.flush_reactions()
    assert board.marks([101, 102, 103]) == {101: {'1️⃣'}, 102: {'1️⃣'}, 103: {'⏳', '2️⃣'}}
    kept = adapter.keep_receipt_progress(c)
    next_c = adapter.take_receipt_progress(key, 2, ['101', '102'])
    assert next_c is kept
    assert next_c._fit_render().startswith(
        '↪ **[message](<https://discord.com/channels/10/20/101>)** "Second task" +1 more\nQueue - **1** - 2️⃣')
    adapter.on_messages_dropped(second.source, ['103'])
    assert 'Queue -' not in next_c._fit_render()
    await adapter.flush_reactions()
    await adapter.cancel_background_tasks()


@pytest.mark.asyncio
async def test_attachment_escape_queue_cap_and_atomic_fitting(monkeypatch, tmp_path):
    adapter, board = setup(monkeypatch)
    first = _event(adapter, board, tmp_path, 200)
    first.raw_message.content = 'a[*_~|`) ]'
    first.raw_message.attachments = [SimpleNamespace(filename='a.png', content_type='image/png')]
    first.raw_message.jump_url = 'https://discord.com/channels/10/20/200'
    adapter._acknowledge_receipt(first.raw_message, first.source)
    key = adapter._event_session_key(first)
    c = adapter.take_receipt_progress(key, 1, ['200'])
    await c._start_task
    assert '** "a\\[\\*\\_\\~\\|\\`\\) \\] · photo"' in c._fit_render()
    adapter._active_sessions[key] = asyncio.Event()
    for mid in range(201, 206):
        event = receive(adapter, board, tmp_path, mid, 'queued ' * 10)
        adapter.on_busy_burst_closed(event.source, [str(mid)])
    full = c._fit_render()
    assert 'Queue - **5**' in full and ' | +2 more' in full
    assert '3️⃣' in full and '4️⃣' not in full
    c._text_limit = 200
    fitted = c._fit_render()
    assert len(fitted) <= 200 and 'Queue -' not in fitted
    assert '](<https://discord.com/channels/10/20/200>)**' in fitted
    c.publish_activity('activity ' * 400)
    fitted = c._fit_render()
    assert len(fitted) <= 200 and '](<https://discord.com/channels/10/20/200>)**' in fitted
    await adapter.flush_reactions()


@pytest.mark.asyncio
async def test_turn_created_progress_is_standalone_with_id_fallback(monkeypatch, tmp_path):
    from gateway.run_turn_progress import GatewayTurnProgressMixin

    adapter, board = setup(monkeypatch)
    event = _event(adapter, board, tmp_path, 300, 'A restored task')
    event.raw_message = None
    event.source.guild_id = '10'
    event.source.chat_id = '20'
    key = adapter._event_session_key(event)
    adapter._record_discord_processing_start = lambda *args, **kwargs: None
    await adapter.on_processing_start(event)
    ctx = SimpleNamespace(progress_compositor=None, session_key=key, run_generation=1,
                          source=event.source, inbound_message_ids=['300'],
                          _progress_reply_to='300', _progress_metadata={}, _cleanup_progress=False)
    turn = SimpleNamespace(_ctx=ctx, _runner=SimpleNamespace(
        _session_state=lambda key: SimpleNamespace(turn=SimpleNamespace(progress_compositor=None)),
        _delivery_adapter_for=lambda source: adapter), _track_compositor_id=lambda c: None)
    c = GatewayTurnProgressMixin.start_progress_compositor(turn)
    await c._start_task
    assert adapter.send.call_args.kwargs['reply_to'] is None
    assert c._fit_render().startswith(
        '↪ **[message](<https://discord.com/channels/10/20/300>)** "A restored task"')


SOURCE = SimpleNamespace(auto_thread_created=False, chat_id='20', parent_chat_id=None, guild_id='10')


def test_queue_header_marks_positions_past_ten():
    shown = []
    header = DiscordProgressHeader(active=['1'], compositor=SimpleNamespace(
        closed=False, set_header=lambda text, compact: shown.append(text)))
    for mid, number in ((1, 0), (2, 10), (3, 11)):
        header.remember(SimpleNamespace(id=mid, content=f'task {mid}'), SOURCE, number)
    queue = shown[-1].split('Queue - ')[1]
    assert '🔟' in queue and '📥' in queue and '⏳' not in queue


NASTY_INPUTS = {
    'emoji': ('🔥 fix it 🚀', []),
    'url': ('actualy no make erros go to https://discord.com/channels/15/16/17 now', []),
    'markup': ('\\_*~|[] a](b) `c` <@1>', []),
    'photo': ('', ['image/jpeg']),
    'video': ('', ['video/mp4']),
    'file': ('', ['application/pdf']),
    'many_photos': ('', ['image/png'] * 3),
    'mixed': ('', ['image/png', 'video/mp4', None]),
    'caption_and_photo': ('look at IMG_0293.jpg', ['image/jpeg']),
}


def capture(header, active):
    """Header variants, full first: main+queue at queue widths 25/12/4, main alone, compact 30/8."""
    compositor = SimpleNamespace(closed=False, reply_to='x', variants=())
    compositor.set_header = lambda text, compact=(): setattr(compositor, 'variants', (text, *compact))
    header.attach(compositor, active)
    return compositor.variants


def render_variants(*inputs):
    """Every header variant for the first input as active and the rest as queued batches."""
    header = DiscordProgressHeader()
    for number, (content, types) in enumerate(inputs):
        mid = 500 + number
        header.remember(SimpleNamespace(
            id=mid, content=content, jump_url=f'https://discord.com/channels/10/20/{mid}',
            attachments=[SimpleNamespace(filename='IMG_0293.jpg', content_type=t) for t in types],
        ), SOURCE, number)
    return capture(header, ['500'])


@pytest.mark.parametrize('name', NASTY_INPUTS)
def test_every_variant_labels_links_with_the_fixed_word_message(name):
    """Discord refuses masked links whose label holds an emoji or URL, and ignores escapes inside
    labels: user text must never be a link label in any variant (main, queue, compact)."""
    nasty = NASTY_INPUTS[name]
    variants = render_variants(nasty, nasty, nasty)
    assert any('Queue -' in v for v in variants)
    for variant in variants:
        labels = re.findall(r'(?<!\\)\[(.*?)\]\(', variant)
        assert labels and set(labels) == {'message'}
        assert variant.count('](') == len(labels) == variant.count('[message](<')


@pytest.mark.parametrize(('content', 'types', 'shown'), [
    ('', ['image/jpeg'], 'photo'),
    ('', ['image/png'] * 3, '3 photos'),
    ('', ['video/mp4'], 'video'),
    ('', ['video/mp4', 'video/webm'], '2 videos'),
    ('', ['application/pdf'], 'file'),
    ('', ['audio/ogg', None], '2 files'),
    ('', ['image/png', 'video/mp4', 'image/png'], '3 attachments'),
    ('look at IMG_0293.jpg', ['image/jpeg'], 'look at IMG\\_0293.jpg · photo'),
    ('see https://x.com/a_b now', [], 'see ‹link› now'),
    ('<@123> <t:1:R>', [], '\\<@123> \\<t:1:R>'),
])
def test_excerpt_describes_attachments_and_escapes_outside_the_link(content, types, shown):
    assert render_variants((content, types))[0] == (
        f'↪ **[message](<https://discord.com/channels/10/20/500>)** "{shown}"')


JUMP = '[message](<https://discord.com/channels/10/20/{}>)'


LINK_LIKE = re.compile(r'://|\bwww\.|discord\.gg/|/invite', re.IGNORECASE)


@pytest.mark.parametrize(('content', 'main', 'compact_8'), [
    ('go to https://x.com/a.', 'go to ‹link›', 'go to ‹…'),
    ('read https://example.com/x, please', 'read ‹link› please', 'read ‹l…'),
    ('(https://x.com/a) `https://z.com`', '‹link› ‹link›', '‹link› …'),
    ('<https://x.com>', '‹link›', '‹link›'),
    ('see https://example.com/abcdefghijklmnopqrstuvwxyz0123456789abcdefghijklmnop', 'see ‹link›', 'see ‹li…'),
    ('hhttps://ttps://example.com/x', '‹link›', '‹link›'),
    ('join discord.gg/abcdefghijklmnopqrstuvwxyz', 'join ‹link›', 'join ‹l…'),
    ('see www.example.com/x.', 'see ‹link›', 'see ‹li…'),
    ('discord.com/invite/abc and DiscordApp.com/invite/xyz', '‹link› and ‹link›', '‹link› …'),
    ('_discord.gg/abc_ hi', '‹link› hi', '‹link› …'),
    ('discord\u200b.gg/abc w\u2060ww.x.com hi', '‹link› ‹link› hi', '‹link› …'),
])
def test_excerpt_link_like_tokens_become_a_marker(content, main, compact_8):
    """Every token Discord could link or embed (any scheme, ``www.``, bare invites) is replaced
    before clipping, so a spliced, punctuated or truncated URL can never become a link."""
    variants = render_variants((content, []), (content, []))
    assert variants[0].startswith(f'↪ **{JUMP.format(500)}** "{main}"\nQueue')
    assert f'1️⃣ {JUMP.format(501)} "{main}"' in variants[0]
    assert variants[-1] == f'↪ **{JUMP.format(500)}** "{compact_8}"'
    for variant in render_variants((content, [])):
        assert len(LINK_LIKE.findall(variant)) == 1, 'only the fixed `message` jump link'


def test_bare_descriptor_fits_whole_or_is_dropped():
    """An attachment-only excerpt is never clipped (`3 attachmen…`): too narrow, it is omitted."""
    mixed = ('', ['image/png', 'video/mp4', 'image/png'])
    variants = render_variants(mixed, mixed)
    assert f'1️⃣ {JUMP.format(501)} "3 attachments"' in variants[0]
    assert variants[1].endswith(f'1️⃣ {JUMP.format(501)}') and variants[2].endswith(f'1️⃣ {JUMP.format(501)}')
    assert variants[4] == f'↪ **{JUMP.format(500)}** "3 attachments"'
    assert variants[5] == f'↪ **{JUMP.format(500)}**'


def test_zero_width_joiner_emoji_survive():
    """Zero-width characters only steer classification; a ZWJ emoji reaches Discord intact."""
    family = '\U0001F468\u200d\U0001F469\u200d\U0001F467'
    variants = render_variants((f'hi {family}', []), (f'hi {family}', []))
    assert f'** "hi {family}"' in variants[0]


@pytest.mark.parametrize('caption', [' \n\t ', '\u200b \u2060\ufeff'])
def test_whitespace_only_caption_is_attachment_only(caption):
    """A caption that normalizes to nothing (whitespace or zero-width characters only) renders as
    ``photo`` (or drops), never `` · photo``."""
    blank = (caption, ['image/png'])
    variants = render_variants(blank, blank)
    assert f'1️⃣ {JUMP.format(501)} "photo"' in variants[0]
    assert variants[2].endswith(f'1️⃣ {JUMP.format(501)}')
    assert variants[3] == f'↪ **{JUMP.format(500)}** "photo"'


def test_long_tokens_render_in_linear_time():
    """Refresh runs on the event loop: a 4,000-char non-URL token (Discord's message limit) in
    the active and three queued captions must not scan quadratically (it took seconds)."""
    long = ('x' * 4000, [])
    started = time.perf_counter()
    variants = render_variants(long, long, long, long)
    elapsed = time.perf_counter() - started
    assert variants[0].count('[message](<') == 4
    assert elapsed < 2, f'header render took {elapsed * 1000:.0f} ms'


def test_descriptor_is_never_clipped_with_the_caption():
    """Room for `` · photo`` is reserved before the caption is cut; when the caption would get
    none, separator and descriptor drop together."""
    variants = render_variants(('A' * 80, ['image/png']), ('A' * 80, ['image/png']))
    queued = [re.search(r'1️⃣ \[message\]\(<[^>]+>\) "([^"]*)"', v) for v in variants[:3]]
    assert [m.group(1) for m in queued] == [
        'A' * 16 + '… · photo', 'AAA… · photo', 'AAA…']
    assert variants[3] == f'↪ **{JUMP.format(500)}** "{"A" * 51}… · photo"'
    assert variants[4] == f'↪ **{JUMP.format(500)}** "{"A" * 21}… · photo"'
    assert variants[5] == f'↪ **{JUMP.format(500)}** "{"A" * 7}…"'


@pytest.mark.asyncio
@pytest.mark.parametrize(('text', 'types', 'inlined', 'shown'), [
    ('(The user sent a message with no text content)', ['video/mp4', 'video/quicktime'],
     [False, False], '2 videos'),
    ('[Content of notes.txt]:\nsecret body\n\nsee attached', ['text/plain'], [True], 'file'),
    ('look here', ['image/png'], [False], 'look here · photo'),
])
async def test_restored_turn_quotes_the_users_caption_not_ingress_text(
        monkeypatch, tmp_path, text, types, inlined, shown):
    """A restored turn has no raw Discord message; its event text is what ingress built
    (adapter.py on_message: placeholder for no text, inlined document bodies before the caption)."""
    adapter, board = setup(monkeypatch)
    event = _event(adapter, board, tmp_path, 400, text)
    event.raw_message = None
    event.source.guild_id, event.source.chat_id = '10', '20'
    event.media_urls = [str(tmp_path / f'm{i}') for i in range(len(types))]
    event.media_types, event.media_text_inlined = types, inlined
    adapter._record_discord_processing_start = lambda *args, **kwargs: None
    await adapter.on_processing_start(event)
    header = adapter._progress_header(adapter._event_session_key(event))
    assert capture(header, ['400'])[0] == f'↪ **{JUMP.format(400)}** "{shown}"'
