# Retired Hermes customizations

[Active contracts](PATCH.md) take precedence. A reused number can refer to a
different design. Reproduce the symptom against the target release before
restoring anything. Commit links point to the fork. Plain SHAs identify recovered
objects whose continued availability on the host is unverified.

## 001 / 016: Update orchestration and notification anchors

Resume a conflicted update and start another from a different Discord thread.
Repeated syncs and stale destinations were possible when hooks and installation
helpers both owned recovery. The legacy updater ended at `4a45c66af44` and
thread anchoring at `82c1380b7f7`. Removal began at `d2f1ec57500`. The later
detached candidate (`852cef97aac`) also yielded to separate preparation, native
drain and installation, and per-run delivery. See active `001`, `016` and `028`.

## 003: Startup command reconciliation

Reconnect during a paced sync and watch for repeated command registration or
a timeout across several successful requests. Per-request deadlines
(`c46f485b6bb`) and resumable reconciliation duplicated native convergence
and rate limiting. Temporary tracing ended at `23a7ab10e1c` and was removed in
`b3c1e30c83a`. Active `003` covers only inherited installation defaults.

## 004: Discord auto-thread rate limits

Send two mentions in the same channel while thread creation returns `429`.
The [last cooldown implementation](https://github.com/ElliotDrel/hermes-agent/commit/a5c2cce0b58134fe3c00131b144ff9c1c4dfea59)
skipped fallback and retry to limit requests. Only the first failed mention
got a notice. Later messages could disappear silently. Earlier versions were
`db6b847fe3` on former main and `8e184eb4a8` on former live.

The cooldown was retired on 2026-12-23 because discord.py already waits and
retries ordinary rate limits. It raises immediately if the required wait
exceeds `max_ratelimit_timeout`, which Hermes sets only during command sync.
[#48](https://github.com/ElliotDrel/hermes-agent/commit/b4f1c8a9439bad995281ed673b566a99b14c5ca8)
restored native seed fallback, one retry and a
[notice for each failed message](tests/gateway/test_discord_channel_controls.py).
Revisit if repeated notices or leftover seed messages become a problem.

## 005: Durable footers and compaction counts

Reply to a decorated message, then inspect saved text and the next request.
Persisting the footer coupled display text to history. The durable hook
(`13b6aaadc07`) and compressor metadata (`b14784c1d47`) gave way to delivery-only
rendering (`62c55abdeef`). The remaining [live count](https://github.com/ElliotDrel/hermes-agent/commit/ad47d1c452735569f956ff6df136bd0096e3e657) reset
when the agent was rebuilt. [Removing it](https://github.com/ElliotDrel/hermes-agent/commit/e5f26edf606e51c48e5a01187f281ff02ee2b6fd) left context usage
and filtering of older footers intact. There is no new persistent counter.

## 006: Windows virtual environment overlay

Start the generated VBS launcher and import a gateway dependency. Native launch
already selects the virtual environment's interpreter. The extra `PYTHONPATH`
entry (`c854ebc6f6a`) became redundant once supported launches could import
their dependencies.

## 008: Restricted Discord cron destinations

Create a continuable job for a channel without a thread ID. The guard
(`982fdd03539`) required an explicit numeric thread for attachment, but a
numeric ID alone could not prove its type. Native targeting was preferred.
`486ddd4b5fa` changed only the test. Explicit warning handling is separate.

## 009: Strict auxiliary provider discovery

Exhaust the configured auxiliary, main and fallback routes. Stable already
blocks unrelated credential discovery with an explicit main provider, so
the extra switch (`5e4a116d76d`) was redundant in that configuration.
Recheck discovery separately if automatic provider selection becomes necessary.

## 010: Separate cron runtime storage

Edit a job and inspect changes to ledgers, locks and output. Moving mutable
data under `cron/runtime` (`692205a960b`, last storage fixes `e4f7961af4d`)
required coordinated migration and backup changes. Native storage was simpler.
This retirement does not authorize moving existing data.

## 011: Windows cron shell selection

Run a shell-script job with a Windows path and both WSL and Git Bash available.
`514c54fb95a` selected verified Git Bash and excluded Windows system launchers.
No current failing job justified the override. Native cron selection resumed
without a claim that it handles every interpreter combination.

## 014: Chrome profile attachment

Fail wrapper attachment and check whether a verified browser endpoint is usable.
`c350fb7bca5` added headed launch and direct CDP fallback. Stable already
isolated profile copies and verified endpoints. The alternative attachment
workflow was no longer needed.

## 017: Turn ownership and restored captions

- Refuse final delivery while a queued successor starts. The old callback
  ownership and drain changes (`616ca945e43`, last combined fix `2d87fff9a76`)
  also governed goals, review release, producer shutdown and pre-worker
  acknowledgement. The [transfer decision](https://github.com/ElliotDrel/hermes-agent/commit/4cda0fd4922c05ce9e312150f0512cbcf463c0d0) kept these
  outside the display change. Retain native lifecycle handling unless separately
  approved. Active `017` owns progress and delivery-aware cleanup only.
- Restore a document with a caption. The [separate caption field](https://github.com/ElliotDrel/hermes-agent/commit/dcf24e802963467ebfb805238cda2eecbd01c83a)
  changed the retry fingerprint, risking a duplicate or refused admission
  across upgrades. The [reversal](https://github.com/ElliotDrel/hermes-agent/commit/de97abe23d47bb219b07dac0e1ef04fd5d6cbf6a)
  uses the descriptor on restore because document text and caption share
  a delimiter. Live inputs still show a caption when available.

## 018: Fixed composition windows

Send two busy messages, then try a lone idle message. The first fixed
`30`-second design reserved one position, re-fetched edits and drained accepted
inputs on restart (`0fdb598bdb9`, last shared fix `2d87fff9a76`). The native
`v0.23.2` FIFO already provided durable admission and capacity refusal.
A [second fixed window](https://github.com/ElliotDrel/hermes-agent/commit/b2f0666d1e8c7c49045e914d5ba8f0c864af7825) delayed even idle input and marked
unqueued messages. Its [revert](https://github.com/ElliotDrel/hermes-agent/commit/29a4f34f25aa0b4550eeb39cac2e422ac8bd62ce) retained the dispatch verdict.
Active `018` and `036` use a sliding busy window and release on idle.

## 019: Codex catalog and context limits

Compare an account catalog limit with a stale static limit, then simulate an
empty catalog. Stable `v2026.9.24` already preferred current-client discovery,
live limits and conservative fallback. The original implementation SHA is
unavailable. `184d03153f3` carried only tests and notes. The audit in
`e4f7961af4d` retired the override without changing compression preferences.

## 020: Heartbeat time windows

Schedule a check-in across the edge of a local time window. `ba7ece90d22`
added timezone-aware admission and optional timestamps. Windowed check-ins
were no longer required, so native scheduling resumed. The script gate in
`034` is a separate feature.

## 022: Restoring paired task snapshots

Resume after a legacy todo call or a single-call tool bridge. Missing recognition
could lose the task list. Stable `v0.23.2` already uses `TODO_LEGACY_ALIASES`
and `is_todo_tool_call` in the agent and TUI, replacing `8bc1956e7b5`.
The capacity fix in [the active ledger](PATCH.md) applies to new writes.

## 024: Lightweight Windows update locks

Check a parent update lock before messaging dependencies load. Stable
`v0.23.2` uses the dependency-free PID probe in `hermes_cli/update_lock.py`,
replacing `94d41fae658`.

## 025: Early HTTP imports and incomplete refreshes

Start repair without HTTP dependencies, then fail a backend refresh across
restart. Stable `v0.23.2` lazily constructs the capped stream in `auth_codex.py`
and moved marker handling to `venv_sync.py`. This superseded `88fb830da73`
and removed the old refresh path. The final exit-status fix was `012165b1339`.
Reopen if a failed refresh reports success.

## 026: Mid-turn work notifications

Finish a delegated task during a parent turn. The former steer-buffer bridge
(`eaca181c20a`) needed custom provenance, refusal and handoff handling.
Stable `v0.23.2` delivers durable `internal_notification` turns through the FIFO.
Completion now waits for the current turn to finish. Reconsider only if that
delay causes a demonstrated problem.

## 027: Pruning-only rearm

Try to prune without a shorter accepted summary. On `v0.23.2` the built-in
engine returns the unpruned list and rejects the candidate before the extra
rearm branch in `7aa45b996f1` can run. Recheck only with an engine that can
reach this state. Stable also stores the prefix digest. Active `027` still
fingerprints the canonical wire content.

## 028: Relocating a staged environment

Move a staged checkout and run its launchers from the final path. The old
managed environment and generated stubs (`fb089ae196e`, last restart fix
`5f170bd495c`) predated path-keyed package-manager generations. Activation now
publishes launchers at the final path. A legacy marker alone cannot upgrade an
old candidate. Stage it again before requesting activation.

## 030: Backported process ownership

Finish a child process after rotating its parent session. Stable `v0.23.2`
already contains the six backported ownership changes through `c4120de2922`
from [upstream #132827](https://github.com/NousResearch/hermes-agent/pull/132827).
The last source change was `7b47bdebd1b`. Active `030` retains only protection
for current routes and truthful launch receipts.

## 034: Script gates for gateway heartbeats

[`d55f00bf3d`](https://github.com/ElliotDrel/hermes-agent/commit/d55f00bf3dca25323d7fc7b180ea900511960bcd)
added `/heartbeat --gate` to skip model turns when a local condition was false.
The sole consumer moved to a plugin using the upstream `ctx.inject_message`
API. It checks the destination and pending input before starting a turn.
Before installing [#35](https://github.com/ElliotDrel/hermes-agent/pull/35),
verify a quiet interval and a delivery, then clear every gated schedule.
An older reader ignores the gate and could fire an unconditional heartbeat.
Reverting also restores the upstream race where a tick can overwrite a
simultaneous heartbeat replacement from another surface.

## Prompt and tool wording

Repeated tool calls motivated [shorter guidance](https://github.com/ElliotDrel/hermes-agent/commit/f6bfa358c2e1e22106cdb6136992501040ad7c0d) in #5.
A separate [delegation change](https://github.com/ElliotDrel/hermes-agent/commit/3f0a7d3ce3d4a65ba6fc6613f7e448f0053a864e) in #23 narrowed when to delegate.
Both changed shared model instructions. [#24](https://github.com/ElliotDrel/hermes-agent/pull/24)
restored upstream [prompt](https://github.com/ElliotDrel/hermes-agent/commit/ef967b61154affa3580848f198ae9250bab7d6dd) and [delegation](https://github.com/ElliotDrel/hermes-agent/commit/a16cf8b948987b8821f07945afe4f2473df59e3e)
wording to avoid maintaining those overrides. Inspect the prompt surface and
delegation description when revisiting either. The [UI experiment](https://github.com/ElliotDrel/hermes-agent/commit/e6c187d1e00de47449f2c9edd76b5ebafff96a5e)
for Discord trigger notes and unrelated dispatch and process changes were
[removed before #5 merged](https://github.com/ElliotDrel/hermes-agent/commit/1f348b84b3e97f39a8ab12d9d62f177abc2a5657). They did not ship with it.

## What the history covers

The ranges include merges, review fixes, tests and documentation. Each starts
at its own upstream base. Use `git log --reverse --topo-order <base>..<tip>`
with the retained objects to inspect a range. The first two histories were
replaced during upgrades and may be absent from a new clone.

| Fork history | Upstream base | Last revision examined | Commits |
| --- | --- | --- | ---: |
| Former main | `v2026.9.24` | `852cef97aac18bfb7a4839c2f46f903313dadad6` | 63 |
| Former live | `v2026.9.24` | `24f509d048840b3ecbb99c401765ed0869932216` | 74 |
| Current live | `v0.23.2` | [`700b8b7c0a2`](https://github.com/ElliotDrel/hermes-agent/commit/700b8b7c0a2c2aae3b669eb89fb725c42cb156f6) | 121 |

The former main ledger identifies `c1f2886c1a4` as installed. The remaining ten
commits are candidate history. Its earlier `v2026.9.14` backup (`1b39b230abc`)
was referenced but unavailable. The recovered audit reports 49 rebase
steps. Original commit identity before that rebase remains unverified.
The [November transfer](https://github.com/ElliotDrel/hermes-agent/commit/7b1b30ba5cabb8e23282737da4e609e7aeb3f708) rebuilt the fork by behavior. Early schema
work used a temporary number before settling on `029`. Staging owns `028`.

The first 116 commits ended at [`6c503ee189`](https://github.com/ElliotDrel/hermes-agent/commit/6c503ee1892bc61ad7ca808e9d05ad067e606e87).
The five later commits cover fork policy (#50), update branch selection (#37),
thread retries (#48), queue numbering (#41) and Windows pipeline containment
([#9](https://github.com/ElliotDrel/hermes-agent/commit/700b8b7c0a2c2aae3b669eb89fb725c42cb156f6)). The [policy squash](PATCH.md#maintained-hermes-changes)
matches its two-commit review branch and counts once in the range.
Unmerged proposals, upstream submissions and review checkouts
do not establish a change to the runtime fork. For example, an isolated
hook-timing experiment (`e171bb6048c`, `682b48a6da3`) also used `026`
but never entered the three histories.

<details>
<summary>Other commits by patch number or change</summary>

The entries in both files identify the key revisions. These are the remaining
commits in each range, grouped by the behavior they affected. Shared changes
appear together. A commit in a range may have been superseded before release.

| Change | Former main | Former live | Current live |
| --- | --- | --- | --- |
| 001 | `dae3cbe53e` `9a15c581d6` `19d9aa3f3c` `f3a32441d8` `ab193e76a8` `81e980729d` `c906b7d612` `b3763dbe41` `7628250ecf` `c9ceb9f376` | — | — |
| 001 + 016 | — | `cdc1a7be4a` | — |
| 002 | `00e2f02bbf` | `f25c8ef364` | — |
| 003 | `894dda8c0a` `72a21adb84` `d28052f3c9` `526ed14b78` `122234a61d` | `220441fcb7` | — |
| 005 | — | — | `be8b1d0572` |
| 007 | `e910986451` | `0fc047f418` | — |
| 012 | `a96468f8dd` `19b23e5bba` `21ac4beb59` `0d9ae3109d` `c4802649d9` `33b0b11f04` `b4cc399d12` `3435dc4092` `87842a5ac7` | `7e58e2c2da` `72900731c7` `cc013c5cfd` | — |
| 012 + 021 + 027 + 028 | — | — | `5470f986e3` |
| 013 | `bfc58a4f52` | `f8856c104d` | — |
| 015 | `78e4ab053e` | `a8cf266edb` | — |
| 016 | — | `39f14be39c` `f440b520fc` | — |
| 017 | `a6daf95322` `0c3b907f36` `c59981fd7c` `46f9f45dcf` `f80111b7e1` | `926cacb1c6` `5a90ef94f6` `e3905a9a4f` `3660ce2c70` | `727ce319eb` `56e366098d` `6c3d0e6b0e` `c219955370` `6238701fae` `48fb99a409` `ff24387488` `941707efe5` `9800e0ef39` `78d3ff294c` |
| 017 + 018 | — | `56f831a7fc` | `01008fd4f7` `8272cfeb8f` `605c24e062` `a267943dc8` `0af88d3373` `e3d78dcc3a` `6df6d4ea67` |
| 018 | `80f33ea986` `cccabc9a6c` | `a0096ce93a` `1d5964896b` | `ed7b95db2b` `269be6d934` `9a474f30c0` `4099cd7b72` `81bb701874` `6ac0413413` `5497bd7f93` `3e374d5853` `a69672bf1c` |
| 021 | `9f38d39723` | `9e19a601cf` `3db2423edd` | — |
| 022 | `a2b80f0135` `11ee1f95b0` | — | — |
| 023 | — | `33327609f0` | — |
| 026 | — | `102edaace1` `4c8539d09f` | — |
| 028 | — | `71f5a6d7f8` `ed240688e1` `976b2f6955` `b7fefa8953` `7ab45c7083` `c3cd91588a` `d06cb65606` `647d987f5f` | — |
| 028 + 030 | — | `52312d15ef` | — |
| 028 + 035 | — | — | `40b170136c` |
| 029 | — | `36fc83ffda` `a1dd44a6d8` `9f16916e20` `440e2934ab` `3144ca3546` `46c6396ed0` `7a24dbbce2` `64bd130d9f` `1722d9383d` `9eae5c5974` `c35f236dca` `420d9518ad` `ac297a4c4c` | — |
| 030 | — | `76a15885d3` `4940ebe4d6` `cb3d997598` `e52531d07a` `e84fe6ad8a` | — |
| 032 | — | — | `b48043fa09` `bb71139bfd` |
| 033 | — | — | `877d2af8ec` `3e3201bba6` |
| 034 | — | — | `18297f5064` `2b988cf20d` |
| 035 | — | — | `f27eb05aca` `53b3529507` `2cf38d8d87` `9afa0582c1` `e3e66a956c` |
| 036 | — | — | `ddd4aa68f9` |
| 037 | — | — | `8b3eb267fb` `5b3ff3385c` `07e8ddcc33` `4a53d2b23c` `6ffc4457c1` |
| 038 | — | — | `5ff4f29399` |
| Maintenance and verification | `f4c3a23b12` `86d45123e2` `a91928734b` `88d85d010f` `8d26f5af75` | `ca7e66005a` `cc4dec582f` `f03792654b` `93dae60ba3` | — |
| Queue settings | — | — | `18491caf59` |
| Replay | — | — | `ed0d0f65d7` |
| Wording and UI | — | — | `7c52c54121` `ac4f5beac1` `f2e8d8f744` `fb61960cd6` `08cdf17d67` `0794dd1e7e` `67a346033a` |

</details>

## 029: Root-union field projection

Original implementation [`3859041c75`](https://github.com/ElliotDrel/hermes-agent/commit/3859041c75108e9377d6e0e1b18000ddfeeaa462)

Stock Hermes strips root `anyOf` and `oneOf` alternatives, hiding fields declared
only in those branches. WHOOP was the only audited server that needed projection.
[WHOOP #28](https://github.com/ElliotDrel/whoop-mcp/pull/28) merged with a flat
`whoop_feedback` schema and server-side validation. Deployment is still pending.

**Removal gate.** Hold [Hermes #49](https://github.com/ElliotDrel/hermes-agent/pull/49)
and activation until all of these checks pass.

1. Deploy WHOOP #28 and refresh discovery. Verify raw `tools/list` lists `title`,
   `description`, `call_id`, `confirm` and `draft_id` directly under
   `whoop_feedback.inputSchema.properties`. Patched `tool_describe` can hide an old server.
2. In a fresh Hermes session without projection, verify the same five fields.
   With publication stubbed, verify a complete draft and explicit confirmation of
   its saved draft succeed, and mixed or incomplete forms fail before handling.
3. Verify all four affected Google Docs tools accept a structured `target`, such
   as `{"target":{"textToFind":"example"}}`. Stringified targets lose automatic
   repair. Callers must send an object. Hold if another required root union appears.

Dispatch safeguards remain tracked in [PATCH.md](PATCH.md#tool-argument-dispatch).
