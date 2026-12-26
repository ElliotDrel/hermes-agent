# Maintained Hermes changes

Base: official stable v0.23.2, `ae2a81ccc00e9b7c06301523e5bb09608397149c`.
`main` stays exact official stable; `live` adds the intents below. Preserve these behaviors when rebasing.

**Fork maintenance.** Keep the fork policy in the root [AGENTS.md](AGENTS.md#fork-maintenance).
Drop this patch when the fork no longer needs separate maintenance rules.

## Verified backups for source updates and staged activation

A quick snapshot could omit a large transcript store. An incomplete backup could
also leave an update running without a usable recovery point. Require one full
ZIP of the root, profiles and declared local memory data after the gateway pause
or activation drain. Keep every archive in a new private directory under the OS
account's `.hermes-update-backups`, outside Git. Legacy backup settings and flags
cannot bypass the gate. Preparation alone leaves the active home untouched.

`hermes_cli/backup.py` supplies the full writer and SQLite copies.
`hermes_cli/update_protection/` checks the archive inventory, file contents,
uncapped SQLite integrity and prior rows, including IDs. `update_cmd.py` and
`update_cmd_commit.py` capture once before the first Git or ZIP move, or before
an outstanding repair. An unchanged checkout without a pending repair skips
capture. A pending channel retirement still requires verification.
`update_pin_stage.py` checks before rename and verifies from the promoted
interpreter. `update_completion.py` and `update_cmd_fleet_verify.py` wait for
verification before reporting success. The maintenance and configuration paths
leave recovery to the operator. Review discrepancies privately beside the ZIP.

The full writer's exclusions still apply. Review skipped directories in the
private `verification.txt` alongside the ZIP. Linked data, missing active `state.db`,
unverified gateway identity or unexplained changes stop rollout. New rows,
tables, columns and files can coexist with the saved data. Compare messages
by ID and skip derived search tables. Run session migrations with the promoted
interpreter before restarting any gateway. Check the specific v33 delegate
tag, generated FTS markers and NULL message UID backfill. Replay the existing
config-only migration registry on a private copy. Accept moved bundled packages
only when the original and replacement both match their recorded origins.
Treat updater output, receipts, pause records, the plugin check timestamp and
numbered Hermes log rotations as transient. Shutdown markers,
ticker files, user skills and job data remain protected during comparison.

A failed comparison leaves the fleet paused. The pause or staged marker binds
a private recovery record to the original archive, profile, checkout and target.
Review `verification.txt` privately and reconcile any discrepancy. Retry the same
command to complete verification without fetching a new revision or replacing
the ZIP. A source retry on the unchanged original baseline settles only that
checkout. A staged retry after promotion requires proof of completed publication.
Unrelated commands leave the verification hold alone. Gateway startup checks
the pause and staged markers before launch preparation, including logon tasks.
The shared gateway entry repeats the check for legacy callers.
A verified staged rollback releases the hold before restarting the old gateway.
The next attempt captures the new state and keeps the previous archive.
If dependency rollback fails, keep gateways stopped and reconcile PM state
with the restored tree before retrying the original `--activate-stage` command.
Refresh the gateway launch files and bootstrap cache only after the data check.
For shared `bin` commands, require ownership by this checkout before and after
publication. Archive retired Windows launchers too. Only post-update comparison
allows missing root `bin/hermes.exe[.<pid>].deleteme` and
`bin/hermes-acp.exe[.<pid>].deleteme` copies. Surviving copies and other files
in that directory remain protected.
The live PID and exact revision are checked separately
after launch. The main-only ZIP fallback stamps the archive commit after the
swap and carries it through maintenance. A missing or mismatched stamp requires
manual review before recovery.
Holder and metadata checks cannot lock out an independent writer after the final check. Windows requires Python 3.13+ for private directories.

Before first deployment, stop all writers and independently verify a full
manual backup. The previous updater cannot create this recovery point.
Rehearse on an isolated copy first, including migration, restart, file changes,
exclusions, storage permissions, Git ancestry and database holders.

Focused check: `scripts/run_tests.sh -j 1 tests/hermes_cli/test_update_protection.py`
uses synthetic profiles and databases. Real upgrades, restart, service ownership,
multi-gigabyte stores and full recovery remain unverified. Remove this patch when
upstream covers both cutovers with equivalent verified retention and comparison.

## HERMES-FORK-038: The Windows launcher restarts a gateway its watchdog ended

Rule: the launcher (`<home>\gateway-service\<task>.vbs`, run by the Scheduled Task and chained by the
Startup entry) starts the gateway again only when the gateway exited 75 and its lifecycle ledger
(`state\gateway.lifecycle.json`), written during that run, names a liveness watchdog
(`loop_liveness_watchdog`, `startup_liveness_watchdog`). It waits 5 seconds, then makes the
checks below, so a stop or an update that begins during the wait counts. After 3 relaunches
in a row it gives up and stays off; a run of an hour or more starts the count again. Each relaunch
and the give-up is a line in `logs\gateway-exit-diag.log` (`launcher.crash_relaunch`,
`launcher.crash_relaunch_gave_up`). It stays off when a stop request (`.gateway-planned-stop.json`) or
the install's update marker exists, when the launcher file is gone (uninstall), and when the ledger
cannot be read. Exit 75 alone never relaunches: an update's pause, a refused second gateway and a
downgrade stop exit 75 too and their owner starts the replacement.

Limits: every other death stays down as before (a kill from outside, out of memory, an uncaught
error, the shutdown watchdog's exit 1, a startup watchdog that fires before the gateway claimed the
ledger). The task's `RestartOnFailure` did not fire on a non-zero exit code (observed twice) and is not
relied on. A gateway started directly, without the launcher (no verified task), is not restarted.
With the Startup entry and no task, a `hermes gateway stop` in the 5 seconds between a crash and
its relaunch does not cancel it (with a task, stop ends the task and the launcher with it). A stale
update marker keeps the launcher off until an update clears it. An install gets the new launcher
when `hermes update` re-renders it, and it takes effect at the next start through the task; the
`hermes update` that brings this change may start the gateway directly once, because the updater
still running the old code does not recognise the new launcher.

Approval: Elliot, 2026-12-23. Touchpoints: hermes_cli/gateway_windows_crash_relaunch.py (`run_lines`,
`plain_run_tail`), gateway_windows.py (`_build_gateway_vbs_script`, one line),
gateway_runtime_service_identity.py (`_vbs_identity`: the loop is checked whole, then read as the
waiting launcher). Docs: website/docs/user-guide/messaging/index.md.
Tests: tests/hermes_cli/test_gateway_windows_crash_relaunch.py (real wscript, real watchdog and
ledger, temporary home); the crash and cap cases fail on the base.
Upstream status: #156780 added a relauncher for the Startup entry only (hermes_cli/gateway_windows_startup.py:
any exit 75, a stop generation, an hourly ledger, a decision process per launch). Not ported: the
task launcher is the one in use here and that design is far larger. Retire 038 when upstream's
task launcher restarts a crashed gateway.
Rollback: revert the 038 commit, then `hermes update` or `hermes gateway install` to re-render the launcher.

## HERMES-FORK-037: `updates.branch` decides which branch a plain `hermes update` follows

Rule: with `updates.branch: live` in config.yaml, every plain `hermes update` (`--check` and
`--stage` too) behaves exactly as if `--branch live` had been typed, whoever runs it. An explicit
`--branch` or `--channel` wins. The setting belongs to the install, so it is read once, as written, from the
default root's config.yaml (no managed overlay, no `${VAR}`; the recorded channel is read the same way) and
`hermes -p other update` follows the same branch. A config that cannot be read, or a value that is not a non-empty string, stops the update before the checkout or gateway is
touched; it never falls back to `main`. Without the setting nothing changes. One line says what is followed.

Limits: the desktop app passes its own `--branch` (its `updates.json` or `main`), which wins over
the setting; keep `updates.auto_switch_parked_branch: false` beside it, which makes that update skip
instead of leaving the branch. The update-available notice does not read the setting: it follows the
checked-out branch, or a recorded release channel. A null value means "not set", like a missing key, an
empty config.yaml or none at all: an update started with another HERMES_HOME goes to `main`.
`--set-channel`, `--install-id`, `--plan`, `--list-venv-holders` and `--activate-stage` never read it.

Approval: Elliot, 2026-12-22. Touchpoints: hermes_cli/main_install_repair.py
(`_follow_configured_update_branch`), main.py (`cmd_update`, one call), config_defaults.py
(`updates.branch`). managed_scope.py (`_load_managed_file`: a strict read rejects a non-mapping root) came with 037
and now serves only the MCP trust check (tools/mcp_tool_handlers.py). Docs: website/docs/getting-started/updating.md, user-guide/configuration.md.
Tests: tests/hermes_cli/test_update_configured_branch.py, test_managed_scope.py (strict read); the configured-branch cases fail on the base.
Upstream status: fork-only; main-tracking installs are the upstream default.
Rollback: revert the 037 commit, or remove `updates.branch` from config.yaml.

## HERMES-FORK-036: A held busy batch starts when the conversation goes idle

Behaviour: with `display.busy_input_mode: queue`, a busy batch (FORK-018) still slides its
`display.busy_text_debounce_seconds` window while the agent works. When the running turn ends
and nothing else holds the conversation, the window has nothing left to wait for and the batch
commits at once: one merged turn, same receipt order, merged message ids and batch-number
reactions. Idle means no adapter session guard and a FIFO drain that ran dry. The drain
runs every kind of turn (first, queued, automation such as a heartbeat or background-task
completion, which hold no guard), stays alive while rows are queued and delivers each reply
before it moves on. Otherwise the window keeps sliding and the batch starts when the last of
guard and drain ends, never ahead of an earlier queued turn or beside it (the FIFO admission
still orders it). A drain that pauses (another worker's turn, an unknown outcome) releases
nothing: its rows still wait, so the window runs its length. A stopping gateway (`_draining`)
releases nothing either, because admission would refuse the batch: shutdown treats it as before. An ordinary restart waits for idle with admission
open, so a batch released there runs first. A reserved download still waits: the commit starts the
turn the moment every member is ready, and if they all fail, the batch behind it is released. The previous turn's final delivery is sent first (guard
released after it; the drain awaits the reply). `/stop` and `/new` while busy, also during an
automation turn, discard the held batch as before, so the stopped turn ending releases nothing. An
idle `/new` right after the release cancels the turn the batch became (the held text is already a
turn then, so it is not dropped) and cannot run in the new conversation: the reset fences
uncommitted input and cancels queued rows.

Approval: Elliot, 2026-12-21. Touchpoints: gateway/session_ingress_burst.py
(`release_idle_burst`, `release_drained_route`), gateway/session_authority.py (`_schedule`:
done-callback on the drain task), gateway/platforms/base.py (`_release_session_guard`). Docs:
website/docs/user-guide/messaging/{index,discord}.md. Tests: tests/gateway/test_idle_release_of_held_burst.py
(replaces test_idle_reset_drops_held_burst.py, which pinned the hold-through-idle behaviour) and
`test_idle_turn_end_waits_for_a_reserved_download_then_starts_the_whole_batch` and the
automation-turn tests in test_discord_receipt_reactions.py; the promptness, download and
automation tests fail on the base.
Upstream status: upstream holds the full window too, so this is an upstream PR candidate.
Rollback: revert the 036 commit; windows are then held to their full length again.

## HERMES-FORK-035: Windows gateway starts through its own Scheduled Task

Intent: a gateway started from an agent session is a child of that session's Job
Object and dies when the session closes; one started by `schtasks /Run` is outside
it. Rule: when this home's own Scheduled Task is verified and enabled, a start runs
it. In every other case (no task, Startup entry, disabled, another home or account,
a customised registration, a missing launcher) the gateway starts directly, as before.

Behaviour: `/Run` is repeated once, because `IgnoreNew` drops it while the previous
launcher is still exiting. The gateway starts directly only when Windows refused every
request, never after an accepted or timed-out one, which could start two. When the task
cannot be read at all, `restart` refuses before it stops anything, and a start with
the gateway down goes directly with a warning.
Limits: gateways that an update cannot map to a profile, and a paused gateway whose
old process is still alive, still use the detached restart watcher.

Priority: the task is registered with priority 4, like a directly started process. The
template's old value, 7, also means low disk priority: beside one busy program, 250 small
database reads took over 19 seconds instead of 0.3, the likely cause of the watchdog exit on
2026-12-22. An older task is not repaired on its own, because the repair deletes the task
before it creates the new one: run `hermes gateway install`.

Approval: Elliot, 2026-12-20; priority 2026-12-23. Touchpoints: hermes_cli/gateway_windows_launch.py
(`resolve_task` over `discover_existing_gateway_service`, `launch_gateway`),
gateway_windows.py (`start`, `restart`, `install --start-now`, Startup fallback),
update_cmd_windows.py (cold starts, and paused profiles whose old process is gone).
Tests: tests/hermes_cli/test_gateway_windows_task_launch.py and the task cases in
test_gateway_job_teardown_live.py, which fail on the base.
Upstream status: #173665 (first version `7b0a9016313`, geofflosophy); retire when upstream
ships the same behaviour. Rollback: revert the 035 commit.

## HERMES-FORK-034: Gate gateway heartbeats with a profile script

Approval: Elliot, 2026-12-20, D4.1. Intent: avoid model turns when a local
condition is false. `/heartbeat every <interval> --gate <script> <prompt>` runs
a script under `HERMES_HOME/scripts` before each tick, with cron's provisional
wake contract: exit zero with `{"wakeAgent": false}` as the last non-empty
stdout line spends the tick silently; any other success appends the scanned
output (8,000 characters max); a crash, timeout or missing script fails open
with a fixed note. See the [heartbeat guide](website/docs/user-guide/features/heartbeat.md).

Scope is the messaging gateway only. A gate is set only by an explicitly
configured gateway admin in a messaging chat; the CLI, TUI, Desktop and local
chats refuse `--gate` and leave the current heartbeat unchanged. `hermes pause`
holds the script as well as the turn on both delivery paths. Only the
gateway poller runs a gate: `HeartbeatManager.due_prompt` never claims a gated
schedule, so a viewer's `due_prompt` RPC, the classic CLI watchdog and the TUI
poller cannot run it ungated, and `_heartbeat_poll_watch` does not stand down
for a viewer when the schedule is gated. `set_gated` is not in the viewer
`session.automation` call table. The poller starts the script on a dedicated
thread pool (`cron/scheduler_script.py` caps it at 10 seconds) and claims on a
later poll. The result is bound to the exact schedule it ran for and expires
after two poll intervals. The `gate` field of the `heartbeat:<session_id>`
`state_meta` row (omitted when empty) is read by an external watchdog.

Residual: a classic CLI attached to a local chat whose gated tick the poller
runs does not paint that turn (it paints only turns it submits). A CLI or TUI
process outside a gateway never runs a gated schedule. `HeartbeatManager.set`
now takes `_CLAIM_LOCK` like pause and resume, so a viewer-thread replacement
cannot be overwritten by a claim, and gateway-thread calls can wait on it.

Windows verification: heartbeat, viewer automation, cron script, slash-command and
TUI heartbeat suites, 28 files: 281 passed, 17 POSIX/Linux skips, 2 failed
(`test_authority_automation.py` probes spawn a subprocess whose scrubbed
environment makes `import asyncio` fail with WinError 10106, before any Hermes
code runs). `scripts/check` reports the same four failing checks and 46 health
findings as `origin/live`, none in the changed files.

Upstream status: generic, upstreamable. Rollback: clear gated heartbeats
before reverting the feature commit. Older versions ignore the gate and would
run those schedules unconditionally.

## HERMES-FORK-033: Refresh gateway identity on every status write

Intent: a reused `gateway_state.json` must identify the current gateway so
`expected_home` accepts the launch home and rejects the previous home.
Approved by Elliot on 2026-12-12. `gateway/status.py` merges the full PID record,
including `hermes_home` and `pidns` (null on Windows), preserving platform state.
The restart regression in `tests/gateway/test_status.py` failed on `e5638089ee`
and passed on `d8b0c5237a` on Windows. Related suites had 100 passes, 3 skips
and 3 failures (Unix `ps` and two launchd cases). All three also failed on
unchanged `live` at `e5638089ee`. Linux was not tested.
Retire when upstream refreshes the same identity fields. To roll back, revert
the PR #18 merge with `git revert -m 1 <merge-sha>` to undo both the fix
(`d8b0c5237a`) and its ledger update.

## HERMES-FORK-032: Windows terminal commands die as a whole tree

Intent: a timed-out or interrupted Windows foreground terminal command never leaves
descendants running. Approval: Elliot, 2026-12-06 (T3 session), "ship it to live and
restart", after a recursive `$(...)` outran `taskkill /T` and left 3,273 bash.exe
(~53 GB) until reboot. Each command spawns suspended into its own job object
(`local_runtime.processes.spawn_server`) with breakaway disabled so Git Bash pipelines
stay contained. Timeout or interrupt closes the job. Normal exit or handoff to the
background registry releases it with `BREAKAWAY_OK` so surviving children can detach.
An unmanaged `gateway ensure` launch inside the terminal stays in the job until release.
Only unreleased trees die with the gateway. Registry kills still use `taskkill /T`.
Drop this patch when upstream contains Windows foreground pipelines through timeout
and interrupt and preserves detached launches after release.
Rollback: revert the containment PR first, then 8176ea9d36 and 54be72d9e7.

## HERMES-FORK-031: Downscale native images and budget user images

Intent: prevent native photos from filling outbound requests. Approval: Elliot,
2026-11-20, change-specific manual override ("DO IT"), narrowed the same day to
existing ingress resizing and one conservative image budget; review fixes approved
in the same session. One normalize_image helper reads an image once, reuses those
bytes in the existing 1568 px vision resize policy, and retains changed pixels in
the profile's content-addressed native-inputs store. CLI/gateway, API retention,
replay and ACP/IDE inline/file images share that helper. Before re-encoding, the
shared resize path applies EXIF orientation to the pixels and removes its tag.
Images with alpha, including palette transparency, keep PNG encoding even when
JPEG is requested. Original files are kept.

Resize/retention failures log and preserve the original image URL/reference;
an unreadable or untranscodable attachment alone is skipped. A corrupt image does
not abort attachment of its siblings. The former agent-to-gateway capture call is
removed. Normalized filenames record both normalized and original SHA-256 values,
so API settlement substitutes the recorded normalized digest without file I/O or
Pillow under the DB writer lock. Cleanup recognizes those filenames.

The existing two send passes share an 8,000,000-byte image budget, leaving 2 MB
for text/tools under Nous's 10 MB cap. Old USER images can retire alongside tool
images, preserving text, roles, pairing and existing batch/cache policy. User latch
ids include the message index, so resending a retired image is a fresh occurrence.
User placeholders say "[image removed to save context]"; tool wording is unchanged.
No provider table, config override, new per-path guard, 413 change or dedupe hook.

Touchpoints: agent/image_routing.py, image_replay.py, image_eviction_policy.py,
context_compressor.py, anthropic_message_convert.py; gateway/session_api_media.py,
session_ingress_media.py; acp_adapter/content.py; tools/vision_tools.py.
Upstream-worthy correctness fix. Risk: resize loses detail; crop/zoom remains.
A corrupt original preserved after resize failure can still fail provider image
validation. Text/tools above the reserved 2 MB can still cross a request cap;
existing 413 recovery remains. Token estimates are learned flat per model@host:
default 1500 tokens for both 2160x2880 and resized 1080x1440. Actual savings unknown.
No paid calls or deployment. Rollback: revert this commit; retained files stay valid.

Verification: original three regressions red on c63f73c1a7; corrupt-photo and
resend regressions red on the first 031 implementation (3 passed, 2 failed,
exit 1). Final canonical Git Bash run: original 12 files plus ACP image coverage
and vision helper tests, 18 files, 302 passed, 0 failed, 1 POSIX-only skip, exit 0.
Same selection against unchanged c63f73c1a7: 293 passed, eight added regressions
and the updated alpha contract failed (9 total), 1 skipped, exit 1. The two EXIF/
alpha cases also fail on b5d0df2db3 before this repair (5 passed, 2 failed, exit 1). One absent-Anthropic-SDK test remains deselected after
its independent identical failure on the base. Single-read, recorded-digest/no-Pillow
settlement, ACP inline/file scaling, corrupt-sibling and resend contracts pass.
AST syntax/scoped whitespace pass. New tests pass Ruff F; six pre-existing
source F401 findings match the base, with no added findings.

## HERMES-FORK-023: Native Windows update drain

Windows updates use the normal restart exit budget, including its after-turn wait.
Upstream's marker-first crash custody (#92091) is kept: the planned-stop marker and
crash-ledger hook precede the socket pause. A gateway that accepts a non-forced pause
sets `_update_pause_pending`, and the planned-stop watcher defers to that
restart-when-idle wait; it also fires only on a marker seen on two consecutive ticks,
so the ACK lands first. The fire is a loop-thread callback that re-checks the flag
(loop FIFO runs the earlier-queued pause request first) and, if it declines, the
watcher keeps polling. `restart_when_idle._run_restart` clears the flag in a `finally`
around `stop()`; a failure before that point (e.g. in the idle wait) is not covered.
Old/unreachable gateways still stop via the marker. The
existing drain reporter shows active work while waiting. Native timeout, forced-stop
fallback, install and restart remain native.

Touchpoints: hermes_cli/update_cmd_windows.py, gateway/run.py
(`_run_planned_stop_watcher`), gateway/run_bootstrap.py (`_pause_for_update_handler`).
v0.23.2 verification: 53 passed, 0 failed (4 POSIX-only skipped) across
test_planned_stop_watcher, test_windows_update_drain, test_control_socket_pause,
test_restart_drain, test_update_concurrent_quarantine and the Windows cold-start
lifecycle suite (incl. the loop-recheck and flag-release tests). The live Windows e2e
test_pause_custody was not run.

## HERMES-FORK-001: Rebase preparation with native installation

Discord `/update` enters the profile's hermes-fork-update skill as an explicit
prepare-only deploy-existing-live user turn. `/update stable` selects stable rebase
preparation. Neither grants install/drain/restart permission. Ordinary admission,
authorization, session history and cached system inputs remain intact; busy
sessions reject. CLI `hermes update` remains backward-compatible. Native pinned
staging and user activation (028) replace the old detached-install handoff.

The update skill reviews keep/adapt/retire decisions in the current run's thread.
Established preferences remain settled; proposed behavior changes wait for Elliot's
decision. Published live may be ahead of the installed checkout even when stable
has not changed. Preparation accepts that clean ancestor state, while unpublished
or divergent installed commits require review. Installation is skipped only when
installed and prepared revisions match; running revision is verified separately.

Preparation reports through its invoking agent turn without arming the old
install-pending marker/watcher. Ordinary native updates retain their reporting.

Touchpoints: hermes_cli/fork_update_entry.py (skill user-turn text), hermes_cli/commands.py
(`update`: `[stable]`, reject), gateway/slash_commands.py (`_handle_update_command`
validates and renders, never spawns), gateway/run_inbound.py (`_hm_cmd_update` plus a
final busy/estop recheck and no orphan-FIFO rescue for the rendered turn),
gateway/run_busy.py (`update` leaves `_PLAIN_COMMANDS`).

v0.23.2 re-port. Authorization: Elliot's change-specific manual override, granted
2026-11-18 (T3 session), to re-port the settled behavior. Protected boundary: this
rewrites one user message's text into the skill invocation, so message bytes and
timing change for that turn only (no system prompt, tool schema, history or cache
prefix change). Residual risk: v0.23.2's shared command-turn admission
(`_admit_command_turn`) now also sees the rewritten turn; the explicit-update guards
keep it out of orphan rescue and reject a busy session after the skill load yields.
Rollback: revert the 001 commit. Upstream's `/update` spawn, its opener-authority
marker and `_update_in_flight` are no longer reachable from `/update`; the marker
readers stay for other writers and `/update` still refuses while a marker exists.
Failure notice wording stays upstream's i18n text (not reworded).
The stable/live choice comes from the handler's parsed `get_command_args()`, passed to
`build_update_invocation(args=...)`; the literal text is never re-split, so `/Update stable`
and `/update@bot stable` select stable exactly as the handler accepted them. The
install/marker preflight is `fork_update_entry.update_refusal`, shared with the Discord slash.
Verification: `test_fork_update_entry` (33), `test_update_command`, `test_prompt_opener_binding`
(marker staged directly), `test_session_race_guard`, `test_commands`,
`test_busy_policy_invariants`, `test_discord_slash_commands` pass; real native skill
rendering and request assembly with a fake provider.

## HERMES-FORK-016: Per-run Discord update reporting

Reuse the invoking thread; create one when invoked outside a thread. Stream native
output and deliver completion to that run, falling back to its configured main chat
on delivery failure. Never inherit a previous home thread. Preserve undelivered
receipts, inspect returned send failures, and mark notices nonconversational.
Preparation can precede the normal restart wait, so the watcher includes that budget.
Share public-thread creation, requester membership and archive settings with
ordinary auto-threads.

Touchpoints: plugins/platforms/discord/adapter.py (`_run_update_slash`, the update
branch of `_register_slash_commands`, `_create_thread` now creates public threads and
joins the requester, as `/thread` does), gateway/run_notifications_update.py
(`_UpdateTarget.send_callback`, `_deliver_update_completion`, watcher budget and
deadline, receipt deferral). Reporting text stays upstream's i18n; the deadline sends no
notice (no new catalog keys) and keeps the receipt.

v0.23.2 re-port. Authorization: Elliot's change-specific manual override, granted
2026-11-18 (T3 session). Residual risk: reporting runs only for an update that writes
the native pending marker; 001's preparation turn no longer arms it, so the shared
sender is exercised by marker-driven native updates and its tests, not by the `/update`
skill turn itself. Behavior changed for every platform, not only Discord: the final
notice is the shared receipt (it quotes the output tail) and an undelivered one is kept
until the marker passes the one-hour adapter-wait bound, then dropped with a warning.
`/thread` also now creates public threads and joins its requester.
A refused `/update` (managed/non-git install, pending marker) is answered before any thread is
created (`update_refusal`). One run makes one fallback decision: after a send fell back to the
main chat, that run's remaining output and receipt go there (runner-keyed by marker identity),
never splitting between thread and home; a new run starts in its own thread again.
Rollback: revert the 016 commit.
Verification: `test_update_delivery_fallback` (8, new), `test_discord_slash_commands`,
`test_update_streaming`, `test_update_command` (receipt-retention test replaces the old
"always clean up" contract) pass; the one environmental `cmd_update` failure reproduces
on the stable base worktree. Live Discord thread creation and delivery fallback are not
exercised.

## HERMES-FORK-005: Discord visual-only response metadata

A bounded transform_gateway_response hook receives the completed agent's live
model/provider, compressor.last_total_tokens and threshold_tokens.
Only Discord final send/edit and queued responses consume its display string.
SQLite/JSON, model-facing messages, post-turn observers and cache prefixes keep the
original answer. Self-authored Discord reply previews and anchored backfill strip
recognized trailing metadata from input copies; earlier stored history is untouched.
The workspace formatter performs no route DB reads, network model metadata or
subscription-quota refresh. Percent is labeled "of compaction trigger" and uses the
effective runtime threshold, including small-context floors/caps, not the nominal
window or configured raw cap. Missing telemetry is not fabricated.
Touchpoints: `gateway/response_metadata.py` (new: `transform_discord_response`,
`prepare_delivery_response`, `delivery_text`, footer strip); `gateway/run_turn.py`
(completion path after persistence, queued first-response lane, streamed-edit
reconciliation using `delivery_response`/`delivery_transformed`);
`gateway/run_turn_runner.py` (read-only telemetry keys on the turn result);
`hermes_cli/plugins*.py` (hook registration); Discord adapter strips (`_keep`, reply
preview). The progress-header percent change (39197b980c) belongs to 017.
When the body already streamed to a split or `__no_edit__` message, the display-only
copy cannot be edited in: the turn is marked `already_sent` and that turn's footer is
dropped rather than re-sending the whole body (review fix; queued lane shares it). A
rejected in-place footer edit (e.g. a Discord 429) takes the same path: the streamed body
stands, the footer is dropped, nothing is posted twice (not for plugin response_transformed).
v0.23.2 verification: tests/gateway/test_response_metadata.py (13), the Discord
free-response suite and run_progress_topics suite (55, incl. four streaming/queued
matrix cases and the failed-footer-edit no-resend case asserting history and result messages stay footer-free) all pass.
Approval: Elliot granted a change-specific manual override on 2026-11-17 (T3 session)
for re-porting this settled behavior onto v0.23.2 after a per-intent assessment of
model-facing effect, failure mode and rollback; it covers the already-committed footer
stripping from Discord reply previews and backfill input (fb3a1caceb).

## HERMES-FORK-015: Windows search pattern transport

Regex and glob arguments use pattern quoting, while filesystem paths keep native
path translation. This prevents backslashes such as \d and \( becoming slashes.
Literal backslash-n remains distinct from a regex newline; multiline parsing is
selected when ripgrep requires it, without a false newline-intent advisory.

Touchpoints: `tools/file_operations_search.py` (glob/`-name`/`--include` and
exclusion-glob args use `_escape_shell_arg(..., translate_path=False)`;
`_pattern_needs_multiline`; the multiline note only when `_pattern_has_regex_newline`).
Regex patterns already use `translate_path=False` upstream (v0.23.2), so no
`file_operations.py` change or new quoting helper is carried. Search-command bytes
only; no model-facing schema, prompt or history change.
Approval: Elliot granted a change-specific manual override on 2026-11-17 (T3
session) to re-port this settled behavior onto v0.23.2 after a per-intent
assessment of model-facing effect, failure mode and rollback. Residual risk: a
literal backslash-n pattern now runs under `--multiline`, which changes match
spans for such patterns only. Rollback: revert this commit.
v0.23.2 verification: `test_search_pattern_backslash_windows.py` (6 passed) plus
auto_multiline, error_guard, pattern_arguments, zero_match_and_multipath,
native_rg, macos_protected_search, engine_selection and hidden_dirs suites pass;
the one failure (`test_search_error_guard` grep-fallback hard error) is
pre-existing on upstream ae2a81ccc0.

## HERMES-FORK-007: Provider duration metadata for quota footers

`AccountUsageWindow.duration_seconds` carries the provider-reported window length:
Codex `limit_window_seconds` and Anthropic's named account-wide five_hour/seven_day
windows (18,000/604,800 seconds). Upstream labels (Session/Weekly/"Current session")
are unchanged; Opus/Sonnet `scope=model` windows stay distinct with no duration, so
they cannot masquerade as account-wide quota. Absent/non-numeric durations stay None.
Touchpoints: `agent/account_usage.py` (`_usage_windows`, `_window_duration`).
No provider request or authentication path changes. Note: the workspace footer plugin
currently classifies from the raw wham/usage payload's `limit_window_seconds` itself
and does not read this field; it is available for consumers of the snapshot.
v0.23.2 verification: 26 passed across the three account_usage suites.

## HERMES-FORK-017: One Discord progress message

Startup restore (approval: Elliot, 2026-12-23). Every Discord receipt while the
gate is closed waits for its turn before showing Working in single-message mode.
With reactions enabled, even the first receipt gets a queue number (018 limits).
With reactions disabled there is no early signal. Do not reserve a live burst
that would intercept the head on replay. Internal turns (boot resume, automation)
keep their own progress while the gate is closed. At any time only one finished
turn's message is kept for a waiting input. Limit: outside startup, a second
automation turn beside a waiting input still shows its own message until it ends.
The base adapter parks before processing hooks, so only replay claims the input
and records its outcome. A failed replay or clean shutdown clears waiting marks.
The queue remains in memory. A crash can leave reactions behind and recovery
still depends on enabled backfill, scan coverage and claim limits. Gate duration
and durable FIFO ordering are unchanged.
Touchpoints: gateway/platforms/base.py, gateway/run_inbound.py, gateway/run_startup.py
and plugins/platforms/discord/adapter_reactions.py. Tests in
tests/gateway/test_discord_receipt_reactions.py cover parked and late-flushed
inputs, internal resume, shutdown, lost adapter and fresh-adapter recovery.
Rollback: revert the startup receipt changes.

Approved by Elliot on 2026-11-21 (T3 session): consecutive queued Discord turns in
single_message mode reuse the same Working message. On completion, waiting
receipt IDs (held/committing bursts and admitted queued input) stage it through the existing
receipt-adoption slot; a fresh compositor resets activity to neutral Working and prevents
late predecessor edits. Each turn reserves its delivery callback before transport awaits,
so a newer generation cannot replace it; deletion waits for all shared delivery checks.
The last delivered turn deletes it; dropped queued input clears
the hand-off through the existing stop/new/refusal cleanup. Failed or unconfirmed delivery
keeps its existing retention rules. Residual: later progress remains above earlier replies,
since Discord cannot move the original message.

Discord pre-posts Working as a standalone message (never a reply) at receipt before downloads;
only a turn carrying one of its owned input IDs adopts that same message. The header reads
`↪ **[message](<url>)** "excerpt"`, with `+N more` for merged inputs. The link label is always
the fixed word `message` (Discord refuses masked links whose label holds an emoji or URL and
ignores escapes inside labels, so user text there printed raw markdown); the excerpt is plain
text after the link, markup-escaped (`<` too, so mentions/timestamps stay literal). Once per
message, before clipping, every whitespace-delimited token containing (case-insensitive substring,
zero-width characters ignored)
`://`, `www.`, `discord.gg/`, `discord.com/invite` or `discordapp.com/invite` becomes `‹link›`,
so the header's only link is the jump link; plain substring checks keep long captions linear,
and a caption that collapses to nothing (whitespace or zero-width only) counts as attachment-only.
Bare domains without a scheme or `www.` (`example.com/x`) stay plain text: Discord only
autolinks scheme-prefixed URLs. Attachments are named by MIME kind and count (`photo`,
`3 photos`, `2 videos`, `file`; mixed kinds `N attachments`), after the caption as ` · photo`;
the descriptor is never clipped: room for it is reserved before the caption is cut, and it is
dropped (with its separator) when it cannot fit. A restored turn (no raw message) quotes the
event text unless ingress replaced it with the no-text placeholder.
A restored document message shows the descriptor only: caption and document text share a
delimiter, and the durable native envelope is deliberately not widened to carry the caption.
Verified 2026-12-20: tests/gateway/test_discord_progress_header.py 40 failed on the prior
header, 42 passed after (3 failed on the previous round; a 4,000-char caption header went from
7.7 s to under 4 ms). A live Queue line shows the queued batch count and up to three
linked previews with the same keycaps as receipt reactions, plus overflow count. Queue merges,
drops and pickup update the existing throttled compositor; handoff re-points the header to the
next batch. Atomic header variants shorten queued excerpts before dropping the Queue line,
then shorten the active excerpt, so length fitting never cuts a masked link. Discord owns the
formatting; the core compositor accepts platform-neutral header variants.

Opt-in display.platforms.discord.progress_compositor: single_message (config.yaml only,
Discord only; a global value never replaces Slack cards or other transports) shows each
turn's progress in one owned temporary message. It is posted concurrently with the turn
(never gating the worker or pre-agent compression) and edited in place. The top header
refreshes every minute with elapsed minutes, iterations, action and available context
usage. Percentage is last_total_tokens / threshold_tokens read from the live compressor,
the same effective compaction trigger the 005 delivery footer uses. Missing usage is
omitted; missing trigger omits percentage; values above 100% stay visible.
Canonical activity is append-only: repeated tools, interim output, compression
start/completion/recovery, and accepted steering stay chronological. Fitting is pure:
render the newest contiguous tail, report hidden tool/message counts, clip oversized
entries without rewriting history. Tool previews retain command/code arguments and
file/URL targets; embedded line breaks become spaces; only an explicit
tool_preview_length caps a preview. Shared Discord limits, secret redaction, bounded
transport, typed edit-failure backoff and one-message ownership remain.

Single-message progress is temporary regardless of cleanup_progress. Ordinary turns delete
it only after confirmed terminal delivery (a delivered error reply counts); refused or
empty delivery and interrupted/cancelled/incomplete turns keep it. Scheduled heartbeats
show normal progress by default (display.heartbeat_progress, normal per-platform
overrides) and delete their own progress on completion, including intentional silence;
false hides execution and pre-agent compression progress, including hold-expiry notices,
without hiding actionable failures. The final owner deletes only its owned ID: two attempts per
ID inside one 25-second budget, ID dropped only on transport-confirmed deletion,
exhaustion retains the message (no sweeper or retry service). A predecessor's compositor
is closed before a queued successor starts. Other transports retain native rendering. This is presentation-only: progress metadata is
nonconversational and no model input, history, cache, admission, FIFO, interrupt or
compression policy changes. Delivery confirmation reaches cleanup through a ContextVar
set around the existing post-delivery firing sites; callbacks retain their per-turn ownership
while delivery awaits transport.

Touchpoints: gateway/progress_compositor.py (new); gateway/run_turn_progress.py
(start_progress_compositor, _composed_status, _send_composed_progress, tool-line,
status-callback and emit branches); gateway/run_turn_runner.py (interim commentary joins
the log; no stream consumer for commentary alone); gateway/run_turn.py (display mode,
cleanup flag, concurrent start, heartbeat gating/cleanup, cap and queued registration,
predecessor close); gateway/run_turn_bubble_cleanup.py (composed delete with retry,
register gating); gateway/run_turn_hygiene.py (pre-agent compression breadcrumb, wait
updater, hold-expiry; explicit HygieneTurnHoldExceeded re-raise because awaits leave no
caller exception frame); gateway/platforms/base.py + base_post_delivery.py
(delivery_confirmed ContextVar); gateway/run_busy.py + run_inbound.py (accepted-steer
progress line); gateway/session_state.py, turn_context.py, run.py, display_config.py,
hermes_cli/config_defaults.py; plugins/platforms/discord/adapter.py (typed edit failure
results: retryable/retry_after/error_kind).

Declined (Elliot, 2026-11-18): the held turn-lifecycle pieces below are not ported
and not to be re-proposed without a new decision (turn lifecycle, not display): the
exact-callback-owner mechanism (owner= on register/pop/fire, the
_post_delivery_owner ContextVar, ownerless-slot isolation, stale-result slot rules);
suppressing sibling post-delivery callbacks (background-review release, goals notices)
when delivery is refused; terminal-owned deferred goals/background release in
run_goals.py and run_turn_runner.py; awaiting producer quiescence and predecessor cleanup
before spawning a drain successor beyond upstream's existing bubble-cleanup handoff;
refusing hygiene work for a turn displaced during the initial post (the post is now
concurrent); an awaited acknowledgement before worker start. Adaptations: heartbeat
turns keep upstream's quiet interim-assistant wiring (agent callback attachment is not
display); /steer command acknowledgement text is unchanged upstream text.
Prior authorization (exact input/cleanup ownership override) covered the pieces above,
not this port: https://discord.com/channels/1517646536505557132/1558581315274805291/1558648435417284670.
Heartbeat progress deletion and hold-expiry status edits run detached and bounded, never
awaited on the turn: neither the running-session guard, the next turn's start nor result
delivery waits on Discord transport (the compositor is closed synchronously and the
turn's own IDs are fixed before the task starts). Ordinary-turn cleanup keeps upstream's
post-delivery callback handoff.
Rollback: revert the 017 commit; no stored rows change.
v0.23.2 verification (offline, fake agents/transports, scripts/run_tests.sh -j 1): 49 gateway/config
files, 670 passed; the only 2 failures, tests/hermes_cli/test_config.py EnvWriteDenylist
near-miss writable cases (git_config_parameters, ld_preload), fail identically on
upstream ae2a81ccc0. Plus 7 adjacent Discord/busy/response-metadata files, 67 passed.
Post-transfer fix: `_progress_build_message` and `_run_agent_queued_followup` read the compositor
attributes with `getattr` defaults (off/None), so partial turn contexts (Slack/queued fakes)
stay untouched; test_slack.py and test_discord_triggering_note_persistence.py pass again.
New/ported 017 suites: progress_compositor (38), composed_progress_lifecycle (27),
compression_progress (17), exact_turn_progress_cleanup (9), progress_steer (7),
discord_message_lifecycle (6), display_config (17), run_cleanup_progress (9),
run_progress_topics (54, incl. the 005 footer cases). 005 agreement: tests assert the header
percent equals last_total_tokens/threshold_tokens read from the same compressor
fields as the footer. Python compile and path-scoped whitespace checks pass. No live
Discord, paid calls, push, staging or restart.
Review fixes: a transport timeout on an edit is retried with bounded backoff (editing stops
only after three consecutive timeouts or a non-retryable error). A timed-out initial send is
not cancelled (that orphaned a created message with no id): its single call is left to report,
a late success is adopted as the owned message, and `settle()` waits for it (bounded) so cleanup
learns the id; it is still never repeated. One still in flight after that wait is no longer
cancelled there (that stranded a ⏳ message Discord had already created, with no id for cleanup
to delete; food-log, 2026-11-20): it gets a 60s grace, is deleted if it lands, else cancelled.
The session authority's drain
(`fire_post_delivery`, `_run_own_post_delivery`) now reports its delivery verdict through
`delivery_confirmed` (False when the reply failed/was refused, the turn was never committed, or
it was cancelled; None when none was owed), so refused delivery keeps progress there as in the
adapter path. Turn-context readers of `progress_compositor_mode` default to "off" when the context has
no such field, so duck-typed contexts in stock tests keep stock (uncomposed) behavior; a timed-out
initial send is only freed by `settle()`, which the pending-send test asserts.
This remains fork-specific progress behavior, not a stock-upstream defect.

## HERMES-FORK-018: Discord receipt acknowledgement and merged-message identity

Discord idle messages keep the existing 0.6s text batch and run immediately, with no
reactions. Busy same-sender user messages merge across text, images, captions and other
attachments through the existing sliding busy-burst window (closed early once the conversation
goes idle, FORK-036). Configure `display.busy_text_debounce_seconds: 30` and
`display.busy_text_hard_cap_seconds: 3600`.
Busy receipts reserve ordered membership in the existing burst holder before downloads and
restart its sliding timer immediately. Admission waits for every reserved input to prepare
(or drop), preserving receipt order even when downloads complete out of order.
Each burst commits as one FIFO turn. With `discord.reactions`, every message in the
open batch gets ⏳ plus the same stable batch number (1️⃣ through 🔟; beyond ten, ⏳ only).
Window close removes ⏳; turn start or drop removes all its marks. Numbers reset once
the conversation has no numbered messages. All display transport work stays detached
and bounded; no working or outcome emoji reactions are sent.

`MessageEvent.absorbed_message_ids` (ordered, deduped, head included, set only when
more than one) is appended by `absorb_turn_input`, so every merge site carries it, and
is persisted in the durable ingress envelope only when more than one (single messages
keep their fingerprint; old rows load with none). Discord replies anchor to the latest
id unless `reply_anchor_override` exists. The model-facing triggering line names the
latest id and, only for merged turns, appends "(merged N messages)". Recovery rows of
every absorbed id are marked with the turn's outcome.

Approval: Elliot, 2026-11-17, T3 session, change-specific manual override after
assessment (protected: merged-message identity and the model-facing triggering line).
Approved by Elliot 2026-11-21 in T3 session.
Residual: numbers may remain after a gateway restart; reaction rate limits may delay marks.

Recovery claim for merged ids: processing start upserts a `processing` row for every id the
turn carries (the head's channel/thread/parent columns, or the restored source's), and a steer
folded into a running turn (`receipt_drops.join_event` -> adapter `on_event_joined_turn`, written
off-loop) does the same, so the reconnect scan skips B and C while the head's claim is live instead
of dispatching them ahead of it. Every claim and completion write is one monotonic upsert over every carried id, head
included (a restored envelope has no live message, so its source supplies the columns); status
only moves processing, then failed/cancelled, then responded, so a steer's delayed claim that lands
after the turn completed cannot undo it. The reconnect scan also skips ids owned by an unresolved
durable envelope (queued, started or unknown, absorbed ids included; one profile-scoped read per
scan, `receipt_drops.pending_envelope_message_ids`): the FIFO runs them, so a second admission would
run the merged input and then its member again. This closes an inherited upstream gap (the same
duplicate existed for any queued message). Residual: the scan snapshot is read once, so an
envelope admitted after it started is covered only by the dedup/claim guards already in place.
Rollback: revert the 018 commit. Fork-specific; no upstream report.

Touchpoints: gateway/platforms/event.py, platforms/base.py (anchor, legacy debounce),
session_envelope.py, session_ingress.py, session_ingress_burst.py, run_inbound.py,
receipt_drops.py (new), hermes_state_runtime.py (pending_native_admissions), plugins/platforms/discord/adapter_reactions.py, adapter.py,
tui_gateway/session_history.py and apps/desktop hydration.ts (legacy-note heal regex
accepts the merge count; TS unverified, no node_modules in the candidate).

Verification (v0.23.2 candidate, scripts/run_tests.sh -j 1): new
test_discord_receipt_reactions.py 12 passed (7 original failed on unchanged ae2a81ccc0; the
5 added for the drop, dispatch-guard, shutdown, unrecorded-mark and steer-join fixes failed
before them), test_discord_reactions.py 4 passed. 138 adjacent busy/burst/ingress/authority/
queue/discord/017/005 files (run in two chunks; Windows 0xc0000142 child crashes are
environmental): 1270 passed, 28 failed. All 28 fail identically on ae2a81ccc0
(feishu 24, serial-reader 2, attachment-receipts 1, session_authority 1). The tui server file
times out at the runner's 300s here; its 16 triggering-note/history tests pass (24 base-failing
tests there are pre-existing). No live Discord, push, staging or restart.

## HERMES-FORK-021: Scoped Discord session messages

An owned Discord turn can send_session_message to an existing conversation of
the same user/profile. Reuse native route resolution, adapter admission and busy
FIFO. Process-local capability supplies identity, generation and shared chain
budgets; tool arguments cannot forge them. Existing routes only, no direct history
writes or bot self-message bypass. Peer content cannot authorize gateway control.
Other transports and delegated/background execution receive no capability.

v0.23.2 transfer: approval Elliot granted a change-specific manual override on
2026-11-17 (T3 session) for re-porting this settled behavior after a per-intent
assessment of model-facing effect, failure mode and rollback; scope is the settled
intent only. Model-facing effect: one `send_session_message` schema in the named
`session_messaging` toolset (never `_HERMES_CORE_TOOLS`), present only on an owned
Discord turn (`GatewayTurnMixin._with_session_messaging` after display settings, on
the owning task; `_resolve_turn_toolsets` strips it from config/background/cold-review
runs; `agent.disabled_toolsets` is the rollback switch), plus the peer text as an
internal, non-control user-role input. Touchpoints: `gateway/session_messaging.py`,
`tools/session_message_tool.py`, `toolsets.py`, `gateway/run_turn.py` (`_run_agent`
binds the capability inside the profile scope; `_with_session_messaging`),
`gateway/session_automation.py` (`admit_route_wake(identity=)`, `session-message` added
to `_ROUTE_WAKE_PRODUCERS` so queued wakes follow a route rotation).
Adaptations: delivery commits a route wake into the destination's durable authority
FIFO (`admit_route_wake`, as kanban/loop wakes do) and falls back to one
`admit_internal_event` through the destination adapter when the target has no committed
conversation; the old private busy-queue branch and the `run_inbound` busy guard are
gone (v0.23.2 already queues internal events without steering). Internal events never
use `session_ingress.admit_message` (`_hm_authority_admission` excludes them), and a
durable wake cannot carry a runtime object, so the shared chain budget is found again by
the delivery's message id in a bounded (512) per-messenger record; an evicted or
restart-lost record fails closed (a reply gets no budget). `send` binds the sender's
profile scope on the event loop (tool workers hop threads), and the destination must
share profile and user. Residual risk: a durable wake runs as the destination's
committed human source (peer text is labelled but not a distinct provenance), adding the
schema changes the tool set of every Discord session, and a restart drops reply budgets.
Rollback: revert the 021 commit (disable via `agent.disabled_toolsets` first).
v0.23.2 verification: 11 passed in tests/gateway/test_session_messaging.py (unit,
schema scope, real GatewayRunner + DiscordAdapter + authority A->B: idle start, busy
durable FIFO order, budget by id, cross-profile/user refusal) and
tests/agent/test_session_message_payload.py (offline wire: role, resume, stable tools,
cache on/off); 13-file adjacent run (registry, toolsets, tools config, wake/automation,
kanban wake) and 9-file turn/busy run passed; the 2 failures in
tests/gateway/test_authority_automation.py also fail on upstream ae2a81ccc0
(WinError 10106 in a clean-env subprocess), not attributed to this change.

## HERMES-FORK-002: Discord personal drafts

Ignore explicit draft/drafts markers (optional slash; whitespace or colon boundary)
before dispatch, history backfill and reply previews. Unrelated words remain input.
Fixed settled behavior only: no configurable markers.
Touchpoints: `plugins/platforms/discord/adapter_drafts.py` (`is_discord_draft_message`);
`adapter.py` `_handle_message` start (live and recovered backfill both pass through it),
`_fetch_channel_context._keep` and the reply-preview read. Drops inbound text only; no
schema, stored history, prompt or cache change.
Approval (protected inbound path): Elliot granted a change-specific manual override on
2026-11-17 (T3 session) for re-porting this settled behavior onto v0.23.2 after a
per-intent assessment of model-facing effect, failure mode and rollback.
Residual risk: a message intentionally starting with the word "draft" is never seen.
Rollback: revert the 002 commit.
v0.23.2 verification: test_discord_free_response.py and test_discord_connect.py, 65
passed, 0 failed, exit 0 (live and recovered dispatch, backfill, reply preview, markers).

## HERMES-FORK-012: Semantic titles and Discord rename

Concise Title Case automatic titles use the
original opener (up to `5000` characters), excluding bound skill bodies. Bare /rename
regenerates from up to `10000` characters of clean history; explicit /rename sets the
thread and session title, including during an active turn, with actionable errors.
Opt-in discord.rename_manual_threads also titles user-created threads; fresh
Discord-name comparison guards a human rename made during title generation;
the edit guard uses the connected client's gateway-fed thread name.
Main input/history, provider routing and cached system/tool inputs remain native.

Rename transaction correction: native `/rename` owns a thread from admission through
confirmation and conditional persistence; duplicates report pending, never DB-only
"already titled". Automatic native renames share that admission. Explicit names
are validated unchanged against Discord's documented 1–100 character limit before
mutation (https://docs.discord.com/developers/resources/channel). Explicit `/rename`
reads the fresh name through native `HTTPClient.get_channel`; `rename_once` resolves
from the connected client's cache (fetching on a miss), checks the expected name,
and confirms the name returned by `thread.edit`, before title/provenance CAS.
There is no post-edit GET. Native uniqueness, Bot Chat, lineage and ended-session
constraints stay enforced. A newer saved manual decision wins.

Discord.py owns auth/proxy and shared route/global rate limits, including native
waiting/retries; the rename wrapper makes one `thread.edit` call, not a guaranteed
single HTTP attempt. One 15-second budget covers lookup, guard and edit. A lookup
timeout is `RenameLookupFailed`; other failures before edit retain their original
error. If discord.py raises `RateLimited`, its retry-after is retained as a local
cooldown and later renames refuse while it is open; there is no guarantee that a
raw HTTP 429 returns immediately. Shared max_ratelimit_timeout is not mutated.
Cancellation leaves no detached rename task and retains command ownership through
settlement of any non-cancellable SQLite worker. Timeout/5xx/other failures after
sending, or an edit response with a different name, report an uncertain visible
outcome, not a fabricated rollback. A confirmed visible change whose DB commit
fails is reported separately. Unsupported relay adapters refuse `/rename` safely
until they offer name confirmation; relay auto-title paths remain untouched.

Protected override: Elliot's rename-only approval:
https://discord.com/channels/1517646536505557132/1558651185500782623/1558652307569119293.
Changes: slash_commands_session.py, hermes_state_titles.py, Discord adapter and
thread_rename.py; tests cover actual native imports, synthetic HTTP, real SQLite,
pending/manual/boundary/cancellation, exact punctuation and lengths, rate limits,
rejections and uncertainty, plus adjacent title/cache/auxiliary-wire invariants.
No schemas, stored model messages/system prompt, provider policy, session routing,
or subagent ownership repair. No migration, production DB write, manufactured
Discord traffic or gateway restart. Discord has no atomic name compare-and-edit;
a human change after the guard remains possible, as does external state movement
after the edit response. Atomic CAS preserves newer saved decisions but
cannot prove nondeterministic model behavior. Rollback: scoped revert before deployment.
Verification: 153 tests passed across 11 named files with isolated dev environment,
canonical runner `-j 1` and retries disabled; syntax and scoped diff checks passed.
Parallel files with an explicitly shared pytest basetemp collided on Windows;
serial per-file verification avoids that harness collision without source changes.
Upstream disposition: fork-only rename transaction correction; session-ownership
issue is intentionally excluded.

v0.23.2 transfer: approval Elliot granted a change-specific manual override on
2026-11-17 (T3 session) for re-porting these settled behaviors after a per-intent
assessment of model-facing effect, failure mode and rollback; scope is the settled
intent only. Title work is auxiliary-call only: main input/history, tool schemas,
provider routing and cached prompts are unchanged. Re-implemented at current
locations: `agent/title_generator.py` (opener limit `5000`, Title Case prompt,
`generate_regenerated_title`/`format_regenerated_title_context`, `10000` history
limit), `hermes_cli/commands.py` (`/rename`, `gateway_only`, `busy_policy="dispatch"`),
`gateway/run_busy.py` (`_PLAIN_COMMANDS`), `gateway/slash_commands_session.py`
(`_handle_rename_command` + ack/CAS transaction), `hermes_state_titles.py`
(`validate_session_title`, `set_session_title_if_current` via the shared
`_set_session_title_in_transaction`; `_resolve_title_conflict(dry_run=)`),
`plugins/platforms/discord/thread_rename.py` (new) and adapter (`rename_thread`
routed through `rename_once` inside upstream's `SemanticThreadRenames.attempt`,
`claim/release_thread_rename`, `get_thread_name`, `rename_manual_threads`),
`gateway/run_topics.py` + `run_turn_progress.py` (manual-thread lane),
`hermes_cli/commands_platforms.py` (`rename` demoted to `/hermes rename` on Slack to
protect Telegram parity), locales (`platform.discord.command.rename.*`, English text).
Adaptations: v0.23.2 already carries the original-opener title input
(`title_user_message`, tests/gateway/test_auto_skill_title_input.py), so the old
`agent/turn_context.py`/`run_turn.py` display_metadata hunk is NOT carried (it changed
no main-model bytes; skipping it avoids persisting extra history metadata). Consequence:
`/rename` regeneration omits an auto-skill-bound opening section rather than guessing
(existing scaffold heuristic). `rename_manual_threads` is config-only; the old
`DISCORD_RENAME_MANUAL_THREADS` env fallback is dropped (non-secret config belongs in
config.yaml). Residual risk: as above, plus the adjacent-test fixtures that faked
`thread.edit` now fake `rename_once`. Rollback: revert the 012 commit.
v0.23.2 verification: 277 passed, 0 failed across the 10 rename/title files
(rename transaction, thread rename, rename command, title generator, regenerated
input, auto-skill input, lane, slash commands, pin, config); 503 passed, 3 skipped
across 12 adjacent files (i18n parity, commands, busy policy, state titles, discord
connect/free-response); 285 passed across slash registry/parity/Slack (exit 0).
Post-transfer fix: `test_discord_auto_thread_prompt_parity.py` now fakes `rename_once` like its
sibling pin test (its fake client had no `http`); 459 passed, 1 skipped across the 16-file
017/018/012 adjacent set.

Round-4 correction (upstream e2e `test_discord_thread_rename_ordering.py`): the rename no
longer bypasses discord.py. `rename_once` guards on the connected client's channel, sends through
that channel's own `edit` (native auth/proxy and shared route/global rate limits) and confirms
the applied name from Discord's PATCH reply; `read_thread_name` (used by `/rename`) does the
fresh lookup via `HTTPClient.get_channel`. `_NativeLimits` and every private discord.py access
are gone, so the round-3 fallback question is moot. Behavior change: no separate pre-PATCH GET
inside `rename_once` or post-PATCH read-back GET (`/rename` still reads fresh first), and a
native 429 with a short retry_after may be waited out by discord.py inside the 15-second budget
rather than returned instantly; over-limit waits raise `RateLimited` and are retained as cooldowns.
A timeout during such a wait reports an uncertain outcome. The upstream test is unchanged.

Always-on rename acknowledgement (scoped approval
https://discord.com/channels/1517646536505557132/1558660005300019211/1558937879563210804):
an admitted native thread rename reads the current visible name and sends a
nonconversational acknowledgement before validation, database preparation or
auxiliary generation. Show current title and either requested title/count or
`Generating new title…`; the normal returned reply reports success or failure.
Overlength requests show exactly the first 100 code points with a marked cutoff
and full count, without truncating executable input. Failed acknowledgement
refuses mutation. Existing context/adapter/pending refusal gates stay intact;
unavailable current-name reads report their error rather than invent a title.
No rename retries, stored history, title-generation inputs or persistence/CAS
policy change. Residual protected timing risk: acknowledgement adds an async
boundary while ownership remains held; fresh adapter compare-and-edit/CAS gates
still reject newer decisions. Rollback the scoped source/test/contract commit.
Verification: 19 passes in four named rename/title suites, retries off, isolated
home/env/temp, including real SQLite unchanged-history/refusal/CAS invariants,
ack-before-generation/validation, Unicode100 cutoff and delivery-refusal tests.
Syntax and diff checks pass; no live Discord test, activation or restart.

## HERMES-FORK-013: Seven-day manual threads

Manual /thread and Discord-tool creation default to `10080` minutes. Auto and
handoff threads use `discord.auto_thread_archive_duration` (config.yaml, bridged into
adapter `extra` by `_apply_yaml_config`), validated against Discord's 60/1440/4320/10080
and falling back to `10080` when unset/invalid. Preserve shared public-thread creation
and requester membership.
Touchpoints: `plugins/platforms/discord/adapter.py` (`DEFAULT_THREAD_ARCHIVE_MINUTES`,
`_auto_thread_archive_duration`, slash/`_create_thread` defaults, auto and handoff
creation), `tools/discord_tool.py` (create_thread default and schema description).
Documented in `website/docs/user-guide/messaging/discord.md` (`discord.auto_thread_archive_duration`).
Protected-boundary approval: Elliot, T3 session, 2026-11-17, change-specific manual
override (tool schema description/default 1440 -> 10080, config reader, defaults).
Residual risk: the discord tool description text changes the cached prefix once at
activation, and the model may now pick 10080 by default. Rollback: revert this commit.
v0.23.2 verification: 90 passed, 0 failed across the five Discord slash/tool/yaml/
auto-thread suites (serial per-file runner); the 1440 literals were at adapter
4468/4753/5283/5384/5396/5504/5517 and discord_tool 379/520/610.

## HERMES-FORK-003: Convergent Discord command synchronization

Native safe synchronization treats unspecified installation types as Discord-owned
application defaults. An API-populated default must not trigger delete/recreate.
Explicit installation types, contexts and other managed fields remain compared.
Native fingerprint persistence, pacing, `429` cooldown and timeout policy stay intact.

## HERMES-FORK-027: Compaction recovery and canonical usage continuity

Usage anchors fingerprint the canonical content selected by the existing
substitute_api_content wire helper (valid nonempty string sidecar on user/assistant,
otherwise content), not both display and wire copies. Clean finalization/SQLite
reload no longer invalidates an unchanged request. A full priced-prefix digest
also rejects earlier rewrites/reordering even when the last priced row survives.
Persist/restore retain that digest. Anchors missing a nonempty `base_prefix_fp`
are rejected by serialization/restoration. Anchors with both digests still match
when every priced message's fingerprint is unchanged. The fingerprint rewrite
invalidates an old anchor when a priced row had a non-null `api_content` field
(previously hashed separately, now canonicalized into `content` or ignored by the
wire helper); rows without it keep the same fingerprint. A valid-format but
mismatching restored anchor is cleared from storage; a legacy-format blob is not
adopted. Accounting falls back to estimation until the next real provider usage
reading captures a fresh anchor; there is no blanket one-time invalidation.
No provider payload, cache key, schema, role/order,
clean display storage, transcript migration or old-history rewrite is introduced.

Dropped on v0.23.2: the earlier pruning-only rearm (delta b: `_finish_compaction_boundary`
`elif` plus `pruning_backoff`). It is unreachable for any in-tree engine: stock `compress()`
returns the unpruned list and `_candidate_rejected` returns first. Dead code without E2E
proof is not wired in; reopen if a context engine that prunes without progress is adopted.

Touchpoints: `agent/usage_anchor.py` (`message_fingerprint` projects a copy through
`substitute_api_content`; `api_content` dropped from `_FINGERPRINT_KEYS`).
Upstream v0.23.2 already carries the priced-prefix digest (`base_prefix_fp`,
`_priced_prefix_fingerprint`) and persistence, so only the fingerprint delta is ported.
Approval: Elliot granted a change-specific manual override on 2026-11-17 (T3
session) to re-port this settled behavior onto v0.23.2 after a per-intent
assessment of model-facing effect, failure mode and rollback. Residual risk: the
fingerprint change only affects local token accounting and alters no provider payload
bytes. Rollback: revert this commit.
v0.23.2 verification: test_compaction_recovery_anchors (14), test_usage_anchor, anti_thrash,
infinite_compaction_loop, turn_context_compaction, split_turn, mid_turn_compaction: 70 passed
in total, 0 failed.

## HERMES-FORK-028: Inert pinned staging and explicit user activation

`hermes update --stage SHA --branch live` prepares exact published source and a
separate relocatable environment without changing active HEAD/refs/dependencies,
profile configuration, PM install state or gateway lifecycle. Reuse native PM
(`pm.build_environment`: pinned toolchain, locked `all` extra, `no_install_project`;
Hermes forbids non-Nix wheels), profile update lock, receipts, holder classification
and rename retry. A relative checkout `.pth` survives whole-tree promotion.

v0.23.2 shape (supersedes the managed-uv/console-stub design): module
`hermes_cli/update_pin_stage.py` plus sibling `update_pin_stage_env.py`. The name
`update_stage` is upstream's desktop progress helper and is never modified or
shadowed. PM keys dependency state by checkout path, so no generation can be built
at the candidate path and moved: activation commits the PM generation and
launchers at the final path in the promoted interpreter (`pm.sync_venv`,
generation collection, `publish_launchers`) as the last step before launch; a
failed sync commits nothing and rolls the trees back. Staging records the active
install's dependency features in the marker (`features`, `features_source`) and builds
the candidate with `all` plus them; activation syncs the same set (`pm.sync_venv(["all",
*features], explicit=True)`). Only a marker staged before this was recorded falls back to
the retained previous tree's extras (pre-PM) or PM's ledger. Plugin dependencies are PM's discovered selection; a conflict fails the sync
(no plugin is disabled) and is only seen at activation, not staging. The marker is
`.<install>.pin-stage.json` (schema 1, same fields as before plus `features`): the pre-v0.23.2
loaded `/restart` handler reads `.staged-update.json` and would run
`-m hermes_cli.update_stage --activate-stage`, which upstream's helper ignores,
stranding a drained gateway. The legacy marker name is still read, but this is
filename compatibility only:
a pre-v0.23.2 candidate does not acquire the new activation module or PM environment
by having its marker accepted and must be staged again with the current mechanism.
Old loaded code cannot stage this lock anyway (its Python 3.11 `uv sync
--locked` is refused by the 3.14-only lock), so a candidate is staged by running
`-m hermes_cli.update_pin_stage --stage` from a reviewed checkout (see the user guide).

Explicit user `/restart` captures the validated pin and uses native drain/Windows
watcher. Activation refuses changed/dirty revisions or live holders, retains the
previous installation, rolls back promotion/import/dependency-publication failures and starts the fresh
gateway (`update_pin_stage_recovery.start_gateway`, also used by recovery) through its verified,
enabled Scheduled Task, so Task Scheduler restarts it after a crash; native `gateway start` runs it
outside the task, unsupervised until the next logon (upstream #173403). No usable task: native
start. All post-promotion readiness/import work runs in the fresh promoted
interpreter, polling exact live PID/code_sha rather than trusting native CLI exit
status or stale status. Receipt dependencies load before relocation; stage/activate
steps name previous_sha/target_sha explicitly. Promotion/probe failures roll back;
after any launch attempt never rename or blindly retry a possibly booting generation.
Remove the consumed marker before launch; a failed start retains both generations,
writes a failed receipt and requires manual native-start/recovery inspection.
Never fetch moving live
at activation. Prepare-only `/update` does not arm install/watch markers or grant
restart permission; `/update stable` alone selects stable rebase preparation.


Windows standalone single-profile detached owner only; unsupported ownership fails.
No UI builds, fleets, undeclared dependency preservation, runtime Python replacement
or state migrations. Keep failed candidates and previous installations. A host crash
between tree renames still needs retained-tree recovery, not a new journal.
Staged/published is not installed or running; activation is user-owned.

Restart preflight correction: supervisor detection for the current PID reads the
native launch context, never blocking IPC back to its own event loop. Candidate
validation runs in `asyncio.to_thread`; restart admission is rechecked after that
yield. Existing explicit-user authorization, candidate refusal, native drain,
watcher and immutable pin remain intact. No control-client transport rewrite.
Authorization: Elliot's change-specific `allow`, following the self-query deadlock
assessment, https://discord.com/channels/1517646536505557132/1558660005300019211/1558929874331111561.
Residual protected risk: validation now yields while state can change; admission
recheck and native activation validation constrain races, not all concurrency.
Rollback: revert these scoped source/tests/contract edits before deployment;
retain both generations after launch rather than renaming a possibly live tree.
Verification: five gateway files passed 71 tests including three new regressions:
loop responsiveness/refusal, restart admission after validation yields, and an
actual disposable Windows named-pipe round trip plus no-self-query owner check.
Native disposable staging/promotion/rollback suite passed all six with explicit
worktree `UV_PYTHON` (the canonical runner cleans that variable and its fixture
initially produced three WinError448 interpreter-discovery errors, not passes).
External-supervisor/control suites passed seven, skipped sixteen platform tests;
skips are not Windows coverage. Syntax/scoped whitespace checks passed. No live
restart, promotion, paid request, model payload/history or runtime mutation.
A corrected candidate cannot change already-loaded preflight code; user-operated
native stop then pinned candidate activation is a recovery route, not a repeated
first-install bootstrap. Future loaded `/restart` uses the corrected path.

Review fixes. Every activation outcome that leaves the old install in place ends with its
gateway running (`update_pin_stage_recovery.recover_gateway`): this includes failing to take the
update lock (a concurrent updater) and the watcher firing at its drain deadline while the gateway
is still exiting (activation then waits up to 60 s for it to leave, else the gateway would never be
restarted). Once `activate()` returns the tree is promoted: the marker is consumed best-effort
(missing/locked tolerated) and a failure before launch never "recovers" the old tree; a marker
that outlives its candidate directory is removed by `/restart` with an explicit message, never a
permanent refusal. If `pm.sync_venv` committed and a later publication step failed (exit 75), the
rollback re-syncs PM to the restored previous tree from the candidate's interpreter and fails
truthfully (naming `hermes update`) when that cannot be done. Staging re-declares the installed
tree's other git remotes (e.g. `upstream`, push URLs included) in the candidate, read-only on the
install. Promotion replaces the install with a fresh single-branch clone, so local stashes, other
local branches and ignored build outputs of the old tree remain only in `.previous-<token>`.

Touchpoints: hermes_cli/update_pin_stage.py + update_pin_stage_env.py + update_pin_stage_recovery.py, hermes_cli/main.py
(`cmd_update` hook), hermes_cli/subcommands/update.py (`--stage`), update_cmd_windows.py
(`project_root` scan arguments), gateway_supervised_restart.py (own-PID preflight),
gateway/slash_commands.py (`/restart`), gateway/run_shutdown.py + run_shutdown_staged.py
(watcher), website/docs/user-guide/staged-fork-updates.md, hermes_cli/update_pin_stage_features.py,
hermes_platform/host (`is_elevated`).

v0.23.2 re-port. Authorization: Elliot's change-specific manual override, granted
2026-11-18 (T3 session) after the re-port assessment, to carry the settled 001/016/028
behavior onto stable v0.23.2. Residual protected risk: the restart/activation path
now also depends on PM's explicit sync and launcher publication running at the final
path under an update lock (a failed sync commits nothing; an interrupted one is
PM's own recoverable transaction), and a plugin-dependency conflict is found at
activation, not staging. No model-facing payload, history or prompt path is touched.
Rollback: revert the 028 commit before deployment; after activation retain both
generations (`.previous-<token>`) rather than renaming a possibly live tree.
Verification (Windows host, canonical runner): `test_update_pin_stage` 7 passed
(real Git/uv/relocation/promotion from the executing candidate interpreter, rollback
on swap and on dependency-publication failure, marker-name isolation, extras carry),
run under a short scratch root (the fixture moves to the drive root when `tmp_path` is deep,
since the cloned candidate plus venv exceed Windows MAX_PATH under a long TMPDIR),
`test_staged_restart` 5 passed (incl. real named-pipe owner preflight and the
candidate-rooted watcher argv). A real `pm.build_environment` build of a fixture
project (isolated home, real PM toolchain) produced a relocatable environment whose
fresh-interpreter probe imported candidate code. Not exercised: `pm.sync_venv` and
launcher publication on a full Hermes tree (no disposable Hermes install with a PM
store), an end-to-end activation from the candidate venv of a full lock, and live
Discord/gateway restart.

2026-11-19 outage fix (carried features, elevation). Incident: the first live activation of the
v0.23.2 pin ran from Windows OpenSSH (elevated admin token) over a pre-PM Python 3.11 install that
had the `messaging` extra but no PM-recorded features. (1) The candidate and the first PM generation
were built from PM defaults, so the promoted venv had no `discord`, and v0.23.2 refuses lazy
installs from a running gateway: the gateway came up with Discord unavailable until `hermes pm
install --tools-only` and `--extra messaging`. (2) Everything activation and its gateway wrote was
owned by BUILTIN\Administrators and PM's tool dirs (`tools/node-*`, `npm-*`) kept Python 3.14's
private tempfile DACL, so normal processes failed with WinError 5 until an admin ran `takeown` +
`icacls /reset`. Fixes: staging derives the active install's features read-only (PM's recorded
extras plus its committed generation, else dist-info of the pre-PM venv matched against
`[project.optional-dependencies]`; nothing imported from the active tree), builds the candidate with
them, records them in the marker and activation syncs them. `/restart` preflight and activation
refuse, leaving the old gateway running, when a platform the profile has connected lacks its extra in
the staged env. Staging and activation refuse from an elevated token (`hermes_platform.host.
is_elevated`; an elevated refusal never starts the old gateway from that token), and the staged
`venv` gets `pm.filesystem.inherit_parent_acl`. Residual risk: derivation matches distribution names,
not versions; a platform whose dependencies are not an extra is not judged; PM's own tool-dir moves
are unchanged (a non-elevated owner keeps them readable); live Windows ACL/elevation behaviour is
covered by injected-fact tests, not a live elevated run. Rollback: revert this fixup before
deployment. Authorization: Elliot, 2026-11-19: fix outage-causing gaps.

## HERMES-FORK-030: Truthful delegated process completion ownership

Build on upstream PR #132827 pinned at
`c0f3831463acdd5c4b27c19e899f2a008382c8b8`, cherry-picking only its six
intent commits with original authors retained. Shared nonmutating delegate proof
and compression ownership preflight distinguish terminal boundaries from transient
lookup/rotation uncertainty. Suppress child-owned process noise before profile-scoped
batching and watch admission; read live ownership so explicit handoff still delivers.
Real delegation/closeout results are exempt. Preserve upstream's durable
`internal_notification` delivery (026 is retired), claims, retries, user boundaries and
generation/CAS gates.

The terminal result now reports armed notification intent separately from current
child-policy suppression; it no longer claims notification is disabled while a
watcher is armed. Enabled child policy remains enabled. Child teardown and explicit
handoff rules remain native. A current human route on a former worker is authoritative,
even with malformed historical provenance: own/descendant completions stay there;
parent/sibling completions cannot switch away and end that conversation. No rename,
historical repair, prompt/schema/provider-policy change or production migration.

Authorization (protected ownership/timing and future model-facing result):
https://discord.com/channels/1517646536505557132/1558630048498454599/1558652630803288205.
Risk: legitimate cross-boundary completions are conservatively dropped rather than
rewriting an already-affected route; durable delegation records remain readable.
Deterministic offline evidence cannot prove all model behavior or live transport.
Rollback: revert 030's adaptation and its six attributed prerequisite commits as one
intent; no database rollback/repair. No runtime activation performed.

Touchpoints: gateway/run_notifications.py, tools/process_registry.py,
process_registry_notifications.py, terminal_tool_background.py and gateway/tools tests.
Import conflict adaptation retains the fork's local delivery-target helper.
Additional adaptation protects current former-worker routes and truthful launch receipts.
A current route whose row is missing stays retryable and one with unreadable provenance is
terminal for parent/sibling completions; own/descendant completions still deliver
(the stock relay-followup test helper therefore supplies the chat's current human row)
(completion_current_route_history 17 and async_delegation_session_binding 84 pass).
328 tests passed, zero failed/skipped, exit 0 in 310.0s across 12 named files via
`scripts/run_tests.sh -j 1 --basetemp=<isolated-worktree-scratch>/pytest-final --tb=short`:
async_delegation_session_binding, background_process_notifications, completion_owner_retry,
completion_current_route_history, completion_admission, completion_delivery,
completion_session_boundary, gateway/agent runtime_notification_bridge,
terminal_child_notification_state, terminal_watcher_arming, subagent_process_handoff.
Includes real SQLite route/history/durable dispositions, A/B/A profile policy/live
handoff, registered terminal-result dispatch, and cached/uncached offline provider
requests with prefix/persistence/resume/compaction invariants. Syntax and scoped diff checks
pass. Use serial workers when explicitly forwarding one shared pytest basetemp:
parallel subprocesses otherwise collide on Windows open SQLite fixture directories.
Upstream remains a pinned unmerged salvage; #131597 was not imported.

v0.23.2 transfer: the six salvaged #132827 commits are upstream (dc29b0d2e9, 38c82c81fb,
0b86710cef, a6d1c24946, a481580f25, 9fd8de912a) and are not carried. Only the
fork-only current-route protection and truthful-receipt adaptations remain active.

v0.23.2 re-port (2026-11-17): Elliot granted a change-specific manual override on
2026-11-17 (T3 session) for re-porting this settled behavior; scope is the settled
intent only (commits 496866cebc and ef7f73edd8, nothing else). Touchpoints now:
gateway/run_notifications_ownership.py (`_lookup_completion_owner` refuses to switch
away from a former-worker current route; upstream moved it out of run_notifications.py),
tools/terminal_tool_background.py (`notification_suppressed`, live-policy `subagent_note`,
`heartbeat_ignored`, heartbeat armed only when the policy surfaces), tools/terminal_tool.py
(promoted-note receipt no longer promises delivery under suppression). Residual risk and
rollback as above: revert the 030 commit. v0.23.2 verification: 202 passed, 0 failed,
exit 0 across 11 files (async_delegation_session_binding, background_process_notifications,
completion_owner_retry, completion_current_route_history, completion_admission,
completion_delivery, completion_session_boundary, completion_ownership_proof,
terminal_child_notification_state, terminal_watcher_arming, subagent_process_handoff);
the old gateway/agent runtime_notification_bridge suite does not exist on v0.23.2.

Parent integrated concurrent live schema/progress fixes (intent 029 remains schema;
this intent is 030), then independently verified 356 passing tests across those 12
files plus root_union_schema_visibility and composed_progress_lifecycle (exit 0,
294.8s). Independent review found foreground timeout promotion still promised a
notification while child policy suppressed delivery. The effective registered
terminal dispatch now verifies both explicit-background and foreground-promotion
receipts. Fixed the existing promotion-note consumer, then reran three terminal/
handoff suites: 12 passed, 0 failed, exit 0, 22.6s. No live transport evidence claimed.

## HERMES-FORK-029: Preserve root-union tool fields

Before removing unsupported root `anyOf`/`oneOf`, project inline branch fields
into model-facing arguments. Normalize fragments using the existing model pass
before comparing alternatives, while preserving wire keys. Keep identical fields
once, preserve conflicting schemas as nested `anyOf`, and expose a native type
only when every normalized alternative explicitly agrees. Root properties retain ownership and constraints; only shared
branch requirements become global. Raw MCP/server validation schemas are unchanged.

Touchpoints: `tools/schema_sanitizer.py` and `tools/arg_coercion.py`. Coercion uses
projected wire properties; reversal respects enclosing and supplied keys and each
branch's actual exposed rename map. Native types, const/enum, required keys and
closed objects can disambiguate a rename. Agreed siblings still reverse when
another key is ambiguous; unknown, unmatched, ambiguous or colliding keys remain
unchanged for server validation. Bare-string schema fragments use existing
normalization; boolean/non-dict fragments pass through without crashing.
Projection, model exposure and branch-reversal evidence share bare-string,
type-array, nullable-union and ref-sibling normalization. Agreed types retain
nullable hints; a null discriminator keeps all nullable rename candidates possible.
Root requirements and legacy flags are collected before normalization can prune them.
For native lists, select compatible inline union arms before item descent. Their
item schemas use the existing per-key agreement logic; enclosing items keep
ownership, opaque viable arms block guesses, and supplied wire keys never get
overwritten. No general resolver or new validation layer is introduced.
Unambiguous JSON-container decoding precedes the single key-reversal pass,
using projected model-spelled properties. String-compatible and opaque arms retain
the original string. The later raw type-array pass cannot override that decision;
recursive dispatch normalization uses the same guard. Existing standalone walker
and unrelated scalar coercion remain native; restored wire names are not fed
through a second reverse map.

Authorization: Elliot *** 1558586766108135495, "Your plan sounds good. Execute
on it.", approved the specific raw MCP schema -> sanitizer -> model definitions ->
tool_describe loss assessment and scoped source fix instead of a WHOOP workaround.
Protected impact: model tool-schema bytes and cached definitions change. Projection
is permissive and drops branch correlations; original handlers enforce alternatives.
Deterministic checks cannot prove every model behavior safe.

Root-union branches that are local `$ref`s are resolved against the root schema
(`resolve_local_schema_ref`) before projection, so model exposure and the matching
reversal see the referenced fields; one small regression test covers it (review fix).

Verification: two end-to-end invariant tests (plus that one `$ref`-branch regression)
in `tests/tools/test_root_union_schema_visibility.py`, without parametrization or a
case-matrix loop. The schema-only WHOOP fixture passes through real MCP conversion,
registry, cached/uncached model definitions and actual `tool_describe` dispatch:
all five fields retain their server constraints, and raw server validation still
accepts each valid alternative while rejecting incomplete or mixed arguments.
A small representative raw-registry schema exercises model definitions -> actual
dispatch, unanimous boolean coercion across bare-string/dict and nullable
type-array/dict alternatives, enclosing wire ownership, nullable-const nested
rename evidence, and ambiguous names left unguessed while agreed siblings reverse.
One array-or-string payload contract now verifies sanitized required item fields
reverse through actual dispatch and validate against the original server schema.
The same invariant decodes container-only JSON-encoded objects and arrays back to
validated wire arguments, while mixed array/string, object/string, type-array,
opaque-ref and nested mixed fields retain their accepted strings. No tests,
parametrization or matrices were added.
It bypasses MCP pre-normalization deliberately so nullable-discriminator mismatches
remain observable. Server validation spells out the nonstandard bare-string
boolean solely in its validation copy; the registered schema stays untouched.

Review findings [4239463297](https://github.com/ElliotDrel/hermes-agent/pull/1#discussion_r4239463297)
and [4239463299](https://github.com/ElliotDrel/hermes-agent/pull/1#discussion_r4239463299)
were fetched and reproduced before source edits on `46c6396ed070f3a5be82e9af29b74f62f1cbecef`:
both boolean forms left `"true"` as strings, and nullable-const selection left
`a_b` instead of chosen wire key `a@b`. The same isolated probes now report both
booleans coerced and the selected wire name reversed. Exactly the original two
test functions remain; no parametrization, extra tests or case-matrix loop.

The earlier two-invariant fixture failed on an isolated unchanged git archive of
`eaca181c20a641d27d9132195d7e55fd6632449b` (WHOOP properties empty; projected
confirm_flag absent). Both current invariant tests pass on this branch. The archive received only the
new test file and WHOOP schema fixture; production source was not changed.
Canonical `scripts/run_tests.sh -j 1` acceptance: **259 passed, 0 failed, exit 0**
across `tests/tools/test_root_union_schema_visibility.py`,
`tests/tools/test_schema_sanitizer.py`, `tests/tools/test_schema_boolean_required.py`,
`tests/tools/test_model_tools.py`, `tests/tools/test_mcp_tool.py`,
`tests/tools/test_tool_search.py`, `tests/tools/test_registry.py`, and
`tests/agent/test_tool_arg_coercion.py`. Only the established unchanged-base Windows
exclusions remain: `test_tool_defs_cache_key_sees_config_replacement_with_pinned_mtime`
and `test_windows_location_vars_passed_without_secrets`. No other suite was edited.

**v0.23.2 re-port (2026-11-17).** Approval: Elliot granted a change-specific manual
override on 2026-11-17 (T3 session) to re-port exactly this settled behavior onto
v0.23.2 after a per-intent assessment of model-facing effect, failure mode and rollback.
Residual risk unchanged (model tool-schema bytes for root-union tools; permissive
projection; deterministic tests cannot prove model behavior). Rollback: revert this
commit. Adaptation to upstream drift: `unrename_tool_args(params_schema, args,
root_schema=None)` keeps its `$ref` support (`resolve_local_schema_ref` is applied at
every walk level, to array `items` and to union arms, against the projected root);
`coerce_tool_args` keeps its `$ref`-aware property resolution and `root_schema`
threading. `_preserve_root_union_properties` returns the schema untouched when there
is no non-empty root `anyOf`/`oneOf`, so upstream path refs such as
`#/properties/limit/anyOf/0` still resolve; with a root union, root property fragments
are normalized (a path ref through a root property's own union is the only unresolved
edge). The sanitizer's single-tool path now calls `_normalize_schema_node`
(sanitize + nullable-union collapse + ref-sibling strip) on the projection. The
two-test contract gained one `$ref`'d object property (`ref item`) to prove renamed
keys round-trip through the projection and `$defs`.
v0.23.2 verification: 2 passed (`test_root_union_schema_visibility.py`); 92 passed in
visibility, `test_tool_arg_coercion`, `test_model_tools`, `test_schema_boolean_required`,
`test_schema_sanitizer`, plus 87 passed in `test_tool_search`/`test_registry`, and
`test_mcp_tool` 102 passed. Failures, all identical on unchanged upstream ae2a81ccc0:
`test_tool_defs_cache_key_sees_config_replacement_with_pinned_mtime` and two
`test_mcp_tool` `TestBuildSafeEnv` cases ("Could not determine home directory").
Retries off; worktree-local `.venv`, test home and TMPDIR/TEMP/TMP;
`--basetemp=C:/Users/2supe/All Coding/Hermes-Agent/mcp-schema-visibility/.test-scratch/normalization-acceptance-final`
and `--tb=short`. Python syntax and scoped whitespace checks passed.

Review finding [4239505862](https://github.com/ElliotDrel/hermes-agent/pull/1#discussion_r4239505862)
was fetched and reproduced on `1722d9383d04552a3a96619184a602a93d7bc5c2`:
the extended existing dispatch invariant failed because `payload[0].bad_key`
remained exposed instead of restoring required `bad key` (1 passed, 1 failed,
exit 1). The list path previously read outer `items` before inspecting union arms.
After the scoped repair, the same eight canonical isolated suites passed:
**259 passed, 0 failed, exit 0**, 66.4s; exactly two invariant tests remain.
Same two exclusions, retries off, worktree-local `.venv`/home/TMPDIR/TEMP/TMP,
`--basetemp=C:/Users/2supe/All Coding/Hermes-Agent/mcp-schema-visibility/.test-scratch/array-union-acceptance`
and `--tb=short`. An isolated actual-dispatch probe also verified supplied-key
collisions/unknown keys, string payloads, conflicting array item maps and an
opaque viable arm remain unchanged. Python syntax/scoped whitespace checks passed.
Parent independently reran the combined acceptance: 259 passed, no failures;
syntax and scoped whitespace checks pass. No install/live/lifecycle operations.

Latest finding [4239517814](https://github.com/ElliotDrel/hermes-agent/pull/1#discussion_r4239517814)
was also fetched and reproduced before its repair: with the array-arm fix present,
encoded objects retained nested exposed keys and encoded array-or-string payloads
remained strings (1 passed, 1 failed, exit 1). The mixed array/string decoding
expectation is superseded below: its string arm legitimately accepts that input.
Decoding unambiguous containers before reversal repairs the operation ordering
without double-renaming. That combined acceptance on the
same eight files: **259 passed, 0 failed, exit 0**, 70.2s; same two exclusions and
isolation, retries off, `--tb=short`, and
`--basetemp=C:/Users/2supe/All Coding/Hermes-Agent/mcp-schema-visibility/.test-scratch/container-order-acceptance`.
Exactly the original two invariant functions remain.

Review finding [4239544570](https://github.com/ElliotDrel/hermes-agent/pull/1#discussion_r4239544570)
was fetched and reproduced on `9eae5c59743681265d7b9db1f00845f5fbd562a5` before
production edits: actual dispatch decoded valid JSON-looking mixed/opaque strings
into containers (1 passed, 1 failed, exit 1). The extended representative invariant
now preserves those strings, including nested fields through the later coercion
walk, while native union lists still reverse and container-only encoded object/array
arms decode before reversal and validate against the original schema. The raw
object/string type-array guard also prevents later scalar decoding. Exactly two
invariant functions remain; no general validator or ref resolution was introduced.
Current eight-suite isolated canonical acceptance: **259 passed, 0 failed, exit 0**,
76.0s, same two exclusions, retries off, local `.venv` and test home/TMPDIR/TEMP/TMP,
`--basetemp=C:/Users/2supe/All Coding/Hermes-Agent/mcp-schema-visibility/.test-scratch/string-union-acceptance-final`.
Python syntax, scoped whitespace and AST checks passed (two tests, no decorators).
Parent independently reran all 259 acceptance tests, syntax and whitespace checks;
no live, installation or lifecycle operations were performed.

Limits: no ref resolution/relocation, branch-local definition hoisting, allOf field
extraction or general schema validator. Rename evidence does not evaluate patterns,
ranges or branch correlations and uses native values, not speculative coercion.
Schema-guided JSON-container parsing precedes reversal. Ambiguous renames may fail
server validation rather than guess; mixed/opaque projected types stay uncoerced.
Array-arm selection uses native container type evidence only; it does not evaluate
whole-array constraints/correlations, resolve refs or add tuple/prefixItems support.
An existing item combinator is retained rather than overwritten by an arm combinator.
Container decoding reuses the existing schema walker; no combinator resolver for
deeper JSON-encoded elements/subfields is added. JSON-looking scalar strings are
only decoded in dispatch where the model schema permits the corresponding container
kind and explicit type evidence rules out a string interpretation. Opaque arms
conservatively block decoding; full constraint satisfiability is not evaluated.
Nullable-single-survivor handling and definition-cache policy remain native.

Integration preserves live intent 027; this schema intent is 029; live staging retains 028.
Upstream candidate correctness fix; retain until stable preserves root-union fields.
Rollback: revert this intent-shaped change. Parent independently reproduced both
normalization defects on the previous head, verified the repaired probes, and reran
all 259 acceptance tests. No runtime/profile writes, installation or gateway restart.
Published source is not installed/running behavior; native installation remains
Elliot's action.
