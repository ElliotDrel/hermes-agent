"""Missed-message recovery must not re-run a message a merged turn already answered.

Discord's text batch and the busy burst each fold several provider messages into ONE turn whose event
keeps only the head's ``message_id``. The recovery ledger used to mark just that head, so once the
300 s dedup TTL lapsed (or after a restart) a reconnect scan found every other member unclaimed,
unanswered by reference and undeduped, and ran it again as its own turn.

Real GatewayRunner, DiscordAdapter (``_handle_message`` ingress), SessionAuthority over SQLite and the
Discord recovery ledger; the agent turn and the transport are stand-ins.

Live merges only. A merged envelope restored by a later authority epoch keeps its member ids, but
authority-recovered rows run no adapter processing hooks, so its members are not ledgered yet.
"""
import asyncio
import datetime as dt
from types import SimpleNamespace

import pytest

from tests.waiting import async_wait_until

CHANNEL_ID = 123
BOT_ID = 999


class _Channel:
    def __init__(self):
        self.id, self.parent_id, self.name, self.topic = CHANNEL_ID, None, 'merged', None
        self.guild = SimpleNamespace(id=777, name='g')
        self.history_messages = []

    def history(self, **kwargs):
        async def pages():
            for message in list(self.history_messages):
                yield message
        return pages()


def _message(discord, channel, message_id, content, *, author_id=42, reference=None):
    return SimpleNamespace(
        id=message_id, content=content, reactions=[], channel=channel, guild=channel.guild,
        author=SimpleNamespace(id=author_id, bot=author_id == BOT_ID, display_name='u', name='u'),
        created_at=dt.datetime.now(dt.UTC), attachments=[], mentions=[], reference=reference,
        type=discord.MessageType.default, message_snapshots=[], stickers=[], embeds=[],
        flags=SimpleNamespace(value=0), webhook_id=None)


async def _gateway(monkeypatch, *, text_batch_seconds, busy_burst_seconds):
    """A wired runner + Discord adapter on the test's isolated ``HERMES_HOME``.

    The home is the suite's autouse one on purpose: runner globals (``gateway.run._hermes_home``) are
    bound to it, so a per-test ``HERMES_HOME`` override of ours made a second case in the same process
    resolve a different profile than the authority's (``profile_mismatch``).
    """
    import discord
    from gateway.config import GatewayConfig, Platform, PlatformConfig
    from gateway.platforms.base import SendResult
    from gateway.run import GatewayRunner
    from gateway.session_authority import initialize_session_authority
    from gateway.session_results import execution_result
    from plugins.platforms.discord.adapter import DiscordAdapter

    monkeypatch.setenv('DISCORD_ALLOWED_USERS', '42')
    monkeypatch.setenv('DISCORD_ALLOW_ALL_USERS', 'true')
    monkeypatch.setenv('DISCORD_MISSED_MESSAGE_BACKFILL', 'true')
    monkeypatch.setenv('DISCORD_REQUIRE_MENTION', 'false')
    monkeypatch.setenv('DISCORD_AUTO_THREAD', 'false')
    runner = GatewayRunner(GatewayConfig(group_sessions_per_user=False))
    adapter = DiscordAdapter(PlatformConfig(enabled=True, token='fixture-token', typing_indicator=False,
                                            extra={'group_sessions_per_user': False}))
    channel = _Channel()
    adapter._client = SimpleNamespace(user=SimpleNamespace(id=BOT_ID, bot=True, display_name='Hermes', name='hermes'),
                                      get_channel=lambda _id: channel, guilds=[])
    adapter._ready_event.set()
    adapter._text_batch_delay_seconds = text_batch_seconds
    adapter._busy_text_debounce_seconds = busy_burst_seconds
    sends = []

    async def send(chat_id, content, reply_to=None, metadata=None):
        sends.append((chat_id, content, reply_to))
        return SendResult(success=True, message_id=f'bot{len(sends)}')
    monkeypatch.setattr(adapter, 'send', send)
    adapter.gateway_runner = runner
    runner.adapters = {Platform.DISCORD: adapter}
    authority = await initialize_session_authority(runner, profile_id='default', instance_id='owner')
    runner._wire_adapter_handlers(adapter, busy_text_mode='queue')
    hold, executed, events = {}, [], []

    async def turn(event, source, quick_key, run_generation):
        executed.append(event.text)
        events.append(event)
        if event.text == hold.get('text'):
            hold['running'].set()
            await hold['finish'].wait()
        captured = execution_result.get()
        if captured is not None:
            captured['result'] = {'final_response': 'ok', 'messages': []}
        return 'ok'
    monkeypatch.setattr(runner, '_handle_message_with_agent', turn)
    return SimpleNamespace(discord=discord, runner=runner, adapter=adapter, authority=authority, channel=channel,
                           executed=executed, events=events, sends=sends, hold=hold)


async def _ingest(rig, message):
    """What ``on_message`` does for an admitted message: claim the dedup id, then ingest."""
    admitted, role_authorized = rig.adapter._discord_message_admission(message, claim=True)
    assert admitted
    return await rig.adapter._handle_message(message, role_authorized=role_authorized)


async def _idle(rig):
    adapter = rig.adapter
    await async_wait_until(lambda: not adapter._background_tasks and not adapter._session_tasks,
                           what='the adapter finished every turn')


def _row(rig, message_id):
    return rig.adapter._with_discord_recovery_db(
        lambda conn: conn.execute('SELECT status, replied FROM discord_messages WHERE message_id=?',
                                  (str(message_id),)).fetchone())


async def _text_batched(rig, members):
    """Quick idle texts merge in Discord's text batch: one turn, replied to by the head."""
    for message in members:
        await _ingest(rig, message)
    await async_wait_until(lambda: rig.executed and rig.sends, what='the batched turn ran and replied')


async def _busy_burst(rig, members):
    """Follow-ups that land while a turn runs merge into one queued burst."""
    rig.hold.update(text='A', running=asyncio.Event(), finish=asyncio.Event())
    await _ingest(rig, _message(rig.discord, rig.channel, 1, 'A'))
    await asyncio.wait_for(rig.hold['running'].wait(), 10)
    callers = []
    for message in members:
        callers.append(asyncio.create_task(_ingest(rig, message)))
        await async_wait_until(lambda: rig.adapter.__dict__.get('_shared_bursts'), what='the burst is held')
    await asyncio.wait_for(asyncio.gather(*callers), 10)
    rig.hold['finish'].set()
    await async_wait_until(lambda: len(rig.executed) >= 2 and rig.sends, what='the merged burst ran')


# Each merge window is a quiet-period timer, wide enough that a loaded runner cannot split the pair.
# Only one window is open per case: live text batches first, so the busy burst needs batching off.
MERGES = {
    'text-batched': (_text_batched, dict(text_batch_seconds=1.0, busy_burst_seconds=0.0),
                     ('first half', 'second half'), 'first half\nsecond half'),
    'busy-burst': (_busy_burst, dict(text_batch_seconds=0.0, busy_burst_seconds=1.0),
                   ('burst one', 'burst two'), 'burst one\nburst two'),
}


@pytest.mark.asyncio
@pytest.mark.parametrize('case', MERGES)
async def test_scan_does_not_rerun_a_message_a_merged_turn_answered(monkeypatch, case):
    drive, windows, texts, merged_text = MERGES[case]
    rig = await _gateway(monkeypatch, **windows)
    try:
        members = [_message(rig.discord, rig.channel, 20 + n, text) for n, text in enumerate(texts)]
        await drive(rig, members)
        await _idle(rig)
        assert merged_text in rig.executed
        # The turn answered every member; only the head carries the reply reference.
        reply = _message(rig.discord, rig.channel, 900, 'ok', author_id=BOT_ID,
                         reference=SimpleNamespace(message_id=members[0].id))
        rig.channel.history_messages = [*members, reply]
        rig.adapter._dedup.clear()  # the reconnect after the 300 s dedup TTL (or a restart)

        async def candidates(_channels):
            for message in members:
                yield message
        monkeypatch.setattr(rig.adapter, '_iter_missed_message_backfill_candidates', candidates)
        monkeypatch.setattr(rig.adapter, '_missed_message_backfill_channels', lambda: {str(CHANNEL_ID)})
        before = list(rig.executed)
        await rig.adapter._run_missed_message_backfill()
        await _idle(rig)
        assert rig.executed == before, f'the scan re-ran {rig.executed[len(before):]}'
        assert [_row(rig, message.id) for message in members] == [('responded', 1)] * len(members)
    finally:
        await asyncio.to_thread(rig.runner.session_store.close_all_db_handles)


def _merged_event(rig, ids, texts):
    """The event a text batch or busy burst hands the authority: the head with its followers absorbed."""
    from gateway.platforms.event import MessageEvent
    source = rig.adapter.build_source(chat_id=str(CHANNEL_ID), chat_type='group', user_id='42')
    head, *followers = [MessageEvent(text=text, source=source, message_id=mid) for mid, text in zip(ids, texts)]
    for follower in followers:
        head.text += f'\n{follower.text}'
        head.absorb_turn_input(follower)
    return head


@pytest.mark.asyncio
async def test_envelope_keeps_merged_members_and_single_message_fingerprints(monkeypatch):
    """A committed merged turn restores with every member; a single message, and an envelope written
    before this field existed, keep their exact payload and ingress fingerprint."""
    from gateway.platforms.event import MessageEvent
    from gateway.session_envelope import restore_native, snapshot_native
    from gateway.session_ingress_media import ingress_fingerprint
    rig = await _gateway(monkeypatch, text_batch_seconds=0.0, busy_burst_seconds=0.0)
    try:
        merged = _merged_event(rig, ['31', '32', '33'], ['a', 'b', 'c'])
        assert restore_native(snapshot_native(rig.runner, merged), rig.runner).message_ids() == ['31', '32', '33']

        single = snapshot_native(rig.runner, MessageEvent(text='a', source=merged.source, message_id='31'))
        legacy = restore_native(single, rig.runner)  # same shape as a row committed before the field
        assert legacy.message_ids() == ['31']
        resnapshot = snapshot_native(rig.runner, legacy)
        assert resnapshot == single
        assert ingress_fingerprint(resnapshot) == ingress_fingerprint(single)
    finally:
        await asyncio.to_thread(rig.runner.session_store.close_all_db_handles)
