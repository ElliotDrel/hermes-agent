# Maintained Hermes changes

The runtime snapshot covers changes from `v0.23.2` (`ae2a81ccc00`) through
[`live` at `700b8b7c0a2`](https://github.com/ElliotDrel/hermes-agent/commit/700b8b7c0a2c2aae3b669eb89fb725c42cb156f6). The fork tracks official stable on `main`.
Review the actual diff at each sync, including unnumbered changes. Keep both ledgers
across rebases and move retired behavior to the [archive](PATCH-ARCHIVE.md) once.
The checks below describe what to reproduce. Past results apply to their tested
revisions only. A source revision alone cannot establish deployment.

**Fork maintenance.** Keep the fork policy in the root [AGENTS.md](AGENTS.md#fork-maintenance).
Drop this patch when the fork no longer needs separate maintenance rules.
[#50](https://github.com/ElliotDrel/hermes-agent/pull/50) merged as
[`eb636f929a`](https://github.com/ElliotDrel/hermes-agent/commit/eb636f929a69f714112a2cb42c339e096b699ae0)
from [`0a2107d0d1`](https://github.com/ElliotDrel/hermes-agent/commit/0a2107d0d1c753e5fbb1c172bafe6f23ac46e1e3) and [`72c94acece`](https://github.com/ElliotDrel/hermes-agent/commit/72c94acece9f7a096656d18e7b15e69500cd84af).
This documentation-only change requires fork PRs to target `live` and
incorporate newer changes from it before merging.

## Changes without patch numbers

### Staged review notices and cron warnings · [`0006f3013a`](https://github.com/ElliotDrel/hermes-agent/commit/0006f3013a78f5e3eb92324e3642053b06db7021)

- With `memory.write_approval` enabled, a save could wait unseen. In
  `agent/background_review.py`, report each staged result with a message,
  including ordinary gated writes. Verbose mode may include the proposed content.
  [Check the notice](tests/agent/test_background_review_memory_scope.py) against
  `/memory pending`. Drop when native review surfaces both saves and proposals.
- A job originating in a thread can deliberately post to a top-level channel.
  `cron/scheduler_delivery.py` suppresses the lost-thread warning for explicit
  targets only. [Compare explicit and inherited targets](tests/cron/test_cron_lost_thread_warning.py).
  Drop when upstream distinguishes them. Delivery routing stays unchanged.

### Gateway replay · [#4](https://github.com/ElliotDrel/hermes-agent/pull/4)

[`8a330f4c69`](https://github.com/ElliotDrel/hermes-agent/commit/8a330f4c698dd4963b7f8b8a0908a3e79a499348) · [`1c8d952448`](https://github.com/ElliotDrel/hermes-agent/commit/1c8d952448b0bc6a341cddc11bd16ee5ea913363) · [`1e0d5177ad`](https://github.com/ElliotDrel/hermes-agent/commit/1e0d5177adf090a0dbb5bd91c42771a022a36b1f)

Rebuilding a timestamped user row could lose its Discord trigger or pending note,
breaking the next request's cached prefix. `gateway/run.py` replays surviving
`api_content` bytes even if timestamp settings change. `agent/replay_cleanup.py`
expires stale confirmations in both copies. A phrase in recalled context alone
discards the unsafe API copy while retaining the authored message. Retire when
[successive requests](tests/gateway/test_timestamp_sidecar_replay.py) preserve
the prefix and [expiry](tests/agent/test_api_content_sidecar.py) respects authorship.

### Todo capacity · [#6](https://github.com/ElliotDrel/hermes-agent/pull/6)

[`9bad1b1377`](https://github.com/ElliotDrel/hermes-agent/commit/9bad1b1377a47be99a11d621cead8d4f3bce7a6a) · [`94c1436ca2`](https://github.com/ElliotDrel/hermes-agent/commit/94c1436ca26b6021f5c09afb624e47c6531ef6e2) · [`620ef44a20`](https://github.com/ElliotDrel/hermes-agent/commit/620ef44a20d435cda4140586bd65d331c1de75bd)

At `256` items a successful merge could silently lose an incoming task or detach
a child. `tools/todo_tool.py` repairs parent cycles first and evicts only untouched
finished leaves in list order. Insufficient space or malformed input rolls back
the merge. Oversized live replacements fail while history replay stays bounded.
Retire when native [capacity tests](tests/tools/test_todo_tool.py) and
[parent-chain checks](tests/tools/test_todo_nested.py) preserve incoming tasks,
parents and the revision on failure. Snapshot restoration is archived under `022`.

### Busy queue configuration · [#17](https://github.com/ElliotDrel/hermes-agent/pull/17)

[`9d5d7c4b81`](https://github.com/ElliotDrel/hermes-agent/commit/9d5d7c4b81d2fd0a714686be070d43d4b240ac23) registers four existing `display` settings in
`hermes_cli/config_runtime_keys.py` so CLI discovery matches gateway readers.
[Round-trip](tests/hermes_cli/test_config_runtime_keys.py) `busy_ack_enabled`,
`busy_text_mode`, `busy_text_debounce_seconds` and `busy_text_hard_cap_seconds`,
then try a misspelling. Retire when native discovery handles all four without
seeding defaults. Queue behavior remains under `018` and `036`.

## HERMES-FORK-058: Windows gateway recovery evidence

Read `logs/gateway-exit-diag.log` in order within one home. On Windows,
`gateway.previous_unclean_exit` links the prior PID to the new startup with
`prior_exit_reason=unknown`. `gateway.previous_watchdog_exit` links the prior PID
and names the watchdog that ended the run. Compare `windows_boot_at` with the
prior exit or matching last heartbeat. `reboot_since_last_alive` reports timing
only. A later boot does not establish why Hermes stopped. A negative result
cannot rule out a shutdown that preserved the boot timestamp.

`gateway.start` records a new process. The existing launcher events below
identify a watchdog retry or give-up. Without them the initiator is unknown.
Look for `gateway.ready` for that PID in the same startup before counting
runtime recovery. Check `serving_state` separately for degraded service.
Missing evidence stays `unknown`. No launcher, task or restart policy changes.

Remove when upstream preserves exit reasons, Windows boot correlation and
runtime readiness together. Upstream `64e8f5bdde0` covers loop and shutdown
watchdogs. Check `startup_liveness_watchdog` separately before removal.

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
allows removal or replacement of root `bin/hermes.exe[.<pid>].deleteme` and
`bin/hermes-acp.exe[.<pid>].deleteme` copies. Other files in that directory
remain protected.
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

[`d48b231df0`](https://github.com/ElliotDrel/hermes-agent/commit/d48b231df0dc544fc88e03e95a39903914854d78) · [`44dc780852`](https://github.com/ElliotDrel/hermes-agent/commit/44dc78085281a618b6758a0784894ff349b4f644) · [Regression check](tests/hermes_cli/test_gateway_windows_crash_relaunch.py)

Compare a recorded watchdog exit with a bare exit `75`. Only the recorded crash may restart,
subject to the stop checks and retry cap.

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

Approved 2026-12-23. Touchpoints: hermes_cli/gateway_windows_crash_relaunch.py (`run_lines`,
`plain_run_tail`), gateway_windows.py (`_build_gateway_vbs_script`, one line),
gateway_runtime_service_identity.py (`_vbs_identity`: the loop is checked whole, then read as the
waiting launcher). Docs: website/docs/user-guide/messaging/index.md.
Tests: tests/hermes_cli/test_gateway_windows_crash_relaunch.py (real wscript, real watchdog and
ledger, temporary home); the crash and cap cases fail on the base.
Upstream status: [#156780](https://github.com/NousResearch/hermes-agent/pull/156780) added a relauncher for the Startup entry only (hermes_cli/gateway_windows_startup.py:
any exit 75, a stop generation, an hourly ledger, a decision process per launch). Not ported: the
task launcher is the one in use here and that design is far larger. Retire 038 when upstream's
task launcher restarts a crashed gateway.
Rollback: revert the 038 commit, then `hermes update` or `hermes gateway install` to re-render the launcher.

## HERMES-FORK-037: `updates.branch` decides which branch a plain `hermes update` follows

[`3d497af4d4`](https://github.com/ElliotDrel/hermes-agent/commit/3d497af4d492ba06c189288cfddd7529783460be) · [`c9af399b26`](https://github.com/ElliotDrel/hermes-agent/commit/c9af399b26eebd7a69cc03f27989beb875479189) · [Regression check](tests/hermes_cli/test_update_configured_branch.py)

Set `updates.branch: live` in the default install root's `config.yaml`. Compare
a plain update, `--check`, `--stage` and `hermes -p other update`. All follow
`live`. An explicit `--branch` or `--channel` wins. Try an unreadable root file
or a blank branch name. The update must stop before touching the checkout or
gateway. Retire when upstream honors the same install-wide default and refusal rules.

[#37](https://github.com/ElliotDrel/hermes-agent/commit/9e1a8662ed227213bfde5eaa9204699e6b5e7f21)
reads that file once. Previously the managed configuration could change between
reads and silently redirect an update to `main`. Branch selection now ignores
managed settings and treats `${VAR}` literally. A missing or null setting, an
empty file or a missing file leaves native branch selection in effect.

Limits: the desktop app passes its own `--branch` (its `updates.json` or `main`), which wins over
the setting; keep `updates.auto_switch_parked_branch: false` beside it, which makes that update skip
instead of leaving the branch. The update-available notice does not read the setting: it follows the
checked-out branch, or a recorded release channel. A separate `HERMES_HOME` without a
branch setting can update to `main`.
`--set-channel`, `--install-id`, `--plan`, `--list-venv-holders` and `--activate-stage` never read it.

Approved 2026-12-22. Touchpoints: hermes_cli/main_install_repair.py
(`_follow_configured_update_branch`), main.py (`cmd_update`, one call), config_defaults.py
(`updates.branch`). See the [update guide](website/docs/getting-started/updating.md).
Remove `updates.branch` to restore native selection. Preserve the separate
[strict managed-config check](tests/hermes_cli/test_managed_scope.py) in
`hermes_cli/managed_scope.py`. The MCP trust check in `tools/mcp_tool_handlers.py`
still relies on rejecting a non-mapping root.

## HERMES-FORK-036: A held busy batch starts when the conversation goes idle

[`92ba98e40b`](https://github.com/ElliotDrel/hermes-agent/commit/92ba98e40b612779aeb2f1c8f9e8c9f976b14178) · [Regression check](tests/gateway/test_idle_release_of_held_burst.py)

Finish a turn with a reserved download still pending. Retire when native idle release waits for
it and preserves FIFO, pause and cancellation.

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

Approved 2026-12-21. Touchpoints: gateway/session_ingress_burst.py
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

[`ddac2ba303`](https://github.com/ElliotDrel/hermes-agent/commit/ddac2ba303b0cf7545a7adb0afe48e442c0271ef) · [`bbc00bb2cf`](https://github.com/ElliotDrel/hermes-agent/commit/bbc00bb2cf0b913586fbc04771743944c9e1af99) · [Regression check](tests/hermes_cli/test_gateway_windows_task_launch.py)

Simulate a timed-out task start and inspect a new registration. Require one launch path and
normal priority.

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

Approved 2026-12-20, priority 2026-12-23. Touchpoints: hermes_cli/gateway_windows_launch.py
(`resolve_task` over `discover_existing_gateway_service`, `launch_gateway`),
gateway_windows.py (`start`, `restart`, `install --start-now`, Startup fallback),
update_cmd_windows.py (cold starts, and paused profiles whose old process is gone).
Tests: tests/hermes_cli/test_gateway_windows_task_launch.py and the task cases in
test_gateway_job_teardown_live.py, which fail on the base.
Upstream comparison [#173665](https://github.com/NousResearch/hermes-agent/pull/173665).
Retire when native launch, resume and priority handling match. Roll back by reverting 035.

## HERMES-FORK-034: Gate gateway heartbeats with a profile script

[`d55f00bf3d`](https://github.com/ElliotDrel/hermes-agent/commit/d55f00bf3dca25323d7fc7b180ea900511960bcd) · [Regression check](tests/gateway/test_heartbeat_poller.py)

Return `{"wakeAgent": false}` from a gate, then fail the script. Retire on equivalent native
gating or after removing all gated schedules.

Approved 2026-12-20. Intent: avoid model turns when a local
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

[`d8b0c5237a`](https://github.com/ElliotDrel/hermes-agent/commit/d8b0c5237a85608f1906cc3c44307244ff364183) · [Regression check](tests/gateway/test_status.py)

Reuse another home's status file after restart. The new process must replace stale identity
without losing platform state.

Intent: a reused `gateway_state.json` must identify the current gateway so
`expected_home` accepts the launch home and rejects the previous home.
Approved on 2026-12-12. `gateway/status.py` merges the full PID record,
including `hermes_home` and `pidns` (null on Windows), preserving platform state.
The restart regression in `tests/gateway/test_status.py` failed on `e5638089ee`
and passed on `d8b0c5237a` on Windows. Related suites had 100 passes, 3 skips
and 3 failures (Unix `ps` and two launchd cases). All three also failed on
unchanged `live` at `e5638089ee`. Linux was not tested.
Retire when upstream refreshes the same identity fields. To roll back, revert
the PR #18 merge with `git revert -m 1 <merge-sha>` to undo both the fix
(`d8b0c5237a`) and its ledger update.

## HERMES-FORK-032: Windows terminal commands die as a whole tree

[`54be72d9e7`](https://github.com/ElliotDrel/hermes-agent/commit/54be72d9e7a284fa077b172a9298a527182f6ac7) · [`8176ea9d36`](https://github.com/ElliotDrel/hermes-agent/commit/8176ea9d36e5ca0571a11390fcbcbef40aabc5c0) · [Regression check](tests/tools/test_local_env_windows_msys.py)

Approved 2026-12-06 after a recursive shell command outran `taskkill /T` and
exhausted memory. On Windows, `local_runtime.processes.spawn_server` starts
each foreground command suspended and assigns it to a Job Object before it runs.
[#9](https://github.com/ElliotDrel/hermes-agent/commit/700b8b7c0a2c2aae3b669eb89fb725c42cb156f6)
disables breakaway while the job is owned. Otherwise Git Bash pipeline children
can escape and survive a timeout or interrupt. Both paths close the job and
terminate its tree. Only unreleased trees die with the gateway.

Normal exit or handoff to the background registry releases the job with
`BREAKAWAY_OK`. Verify that a [released child can launch a detached process](tests/hermes_cli/test_local_runtime_processes.py).
An unmanaged [`gateway ensure` launch](tests/hermes_cli/test_gateway_runtime_ensure.py)
stays in the terminal job until release and survives normal exit. Registry
kills still use `taskkill /T`.

Retire when upstream contains both sides of a Git Bash pipeline through timeout
and interrupt and preserves detached launches after release. To roll back,
revert `700b8b7c0a2` first, then `8176ea9d36` and `54be72d9e7`.

## HERMES-FORK-031: Downscale native images and budget user images

[`09058df372`](https://github.com/ElliotDrel/hermes-agent/commit/09058df372554a0e50b5c0bb0fe3d5b6290ebb68) · [Regression check](tests/agent/test_native_image_budget.py)

Resend a retired photo alongside a corrupt image. Retire when native ingestion, replay and both
send passes bound image bytes while preserving fresh resends.

Intent: prevent native photos from filling outbound requests. The 2026-11-20
change-specific manual override was narrowed the same day to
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
alpha cases also failed before this repair (5 passed, 2 failed, exit 1).
One absent-Anthropic-SDK test remained deselected after
its independent identical failure on the base. Single-read, recorded-digest/no-Pillow
settlement, ACP inline/file scaling, corrupt-sibling and resend contracts pass.
AST syntax/scoped whitespace pass. New tests pass Ruff F; six pre-existing
source F401 findings match the base, with no added findings.

## HERMES-FORK-023: Native Windows update drain

[`0e75109ce4`](https://github.com/ElliotDrel/hermes-agent/commit/0e75109ce41582e8c42ccdb783e6807123b4f0c2) · [Regression check](tests/hermes_cli/test_windows_update_drain.py)

Pause mid-turn and cancel a drain. Retire when native update waits respect accepted pauses and
still stop unreachable gateways.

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

[`474a8a6775`](https://github.com/ElliotDrel/hermes-agent/commit/474a8a67758161220a39061096a0cdb8374aad75) · [Regression check](tests/gateway/test_fork_update_entry.py)

Compare `/update` with `/update stable`. Only the latter prepares a rebase. Retire when native
preparation leaves activation to a separate decision.

Discord `/update` enters the profile's hermes-fork-update skill as an explicit
prepare-only deploy-existing-live user turn. `/update stable` selects stable rebase
preparation. Neither grants install/drain/restart permission. Ordinary admission,
authorization, session history and cached system inputs remain intact; busy
sessions reject. CLI `hermes update` remains backward-compatible. Native pinned
staging and user activation (028) replace the old detached-install handoff.

The update skill reviews keep/adapt/retire decisions in the current run's thread.
Proposed behavior changes require approval. Published live may be ahead of the installed checkout even when stable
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

v0.23.2 re-port. Authorization: a change-specific manual override, granted
2026-11-18, to re-port the settled behavior. Protected boundary: this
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

[`d14fac01c2`](https://github.com/ElliotDrel/hermes-agent/commit/d14fac01c2948332570c1f3ce7cb5d86ab78bcce) · [Regression check](tests/gateway/test_discord_slash_commands.py)

Fail a thread send, then start another update. Retire when native delivery keeps each run
together and retains undelivered receipts.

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

v0.23.2 re-port. Authorization: a change-specific manual override, granted
2026-11-18. Residual risk: reporting runs only for an update that writes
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

[`ad47d1c452`](https://github.com/ElliotDrel/hermes-agent/commit/ad47d1c452735569f956ff6df136bd0096e3e657) · [`3edfe81ce5`](https://github.com/ElliotDrel/hermes-agent/commit/3edfe81ce5c9b4ba5fe6b09613165014fee78023) · [Regression check](tests/gateway/test_response_metadata.py)

Reject a streamed footer edit, then inspect history and the next request. Retire when native
rendering sends the body once and keeps metadata out of replay.

A bounded transform_gateway_response hook receives the completed agent's live
model/provider, compressor.last_total_tokens, threshold_tokens and response_time.
Each reply uses its own progress clock and the stock latency formatter. Timing
starts at turn setup, or at the inherited progress message's start when pre-turn
compression ran. A queued follow-up gets a fresh clock even if it reuses the message.
Only Discord final send/edit and queued responses consume its display string.
SQLite/JSON, model-facing messages, post-turn observers and cache prefixes keep the
original answer. Self-authored Discord reply previews and anchored backfill strip
recognized trailing metadata from input copies; earlier stored history is untouched.
The formatter reads cached quota without making requests. The displayed percentage
uses the effective compaction trigger, including runtime floors and caps.
Retire when stock Discord delivery preserves these fields, cached quota and
history isolation for both streamed and queued replies.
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
Approval: a change-specific manual override was granted on 2026-11-17
for re-porting this settled behavior onto v0.23.2 after a per-intent assessment of
model-facing effect, failure mode and rollback; it covers the already-committed footer
stripping from Discord reply previews and backfill input.

## HERMES-FORK-015: Windows search pattern transport

[`4e32cb3a67`](https://github.com/ElliotDrel/hermes-agent/commit/4e32cb3a6710bc96275482fd63921033bccb3e04) · [Regression check](tests/tools/test_search_pattern_backslash_windows.py)

Compare an escaped glob, regex newline and literal `\\n`. Retire when native pattern transport
and multiline selection agree.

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
Approval: a change-specific manual override was granted on 2026-11-17
to re-port this settled behavior onto v0.23.2 after a per-intent
assessment of model-facing effect, failure mode and rollback. Residual risk: a
literal backslash-n pattern now runs under `--multiline`, which changes match
spans for such patterns only. Rollback: revert this commit.
v0.23.2 verification: `test_search_pattern_backslash_windows.py` (6 passed) plus
auto_multiline, error_guard, pattern_arguments, zero_match_and_multipath,
native_rg, macos_protected_search, engine_selection and hidden_dirs suites pass;
the one failure (`test_search_error_guard` grep-fallback hard error) is
pre-existing on upstream ae2a81ccc0.

## HERMES-FORK-007: Provider duration metadata for quota footers

[`43a6955fd5`](https://github.com/ElliotDrel/hermes-agent/commit/43a6955fd58fb493536bd67555f0ea86f4b21bcd) · [Regression check](tests/agent/test_account_usage.py)

Compare account and model windows. Retire when native snapshots expose durations or no consumer
needs the field.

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

[`2e4a2010f1`](https://github.com/ElliotDrel/hermes-agent/commit/2e4a2010f15d12b6ec0a529e2123293e4abf8855) · [`4d6268a38a`](https://github.com/ElliotDrel/hermes-agent/commit/4d6268a38a690137ff60c31c16ec24e767879ad4) · [`3b94c361f4`](https://github.com/ElliotDrel/hermes-agent/commit/3b94c361f467cfa2cf6bfb2d3d3955be3221191f) · [Regression check](tests/gateway/test_composed_progress_lifecycle.py)

Queue consecutive turns during startup and normal operation. Retire when native progress
preserves queue headers, heartbeat visibility, handoff and delivery-aware
cleanup.

Startup restore (approved 2026-12-23). Every Discord receipt while the
gate is closed waits for its turn before showing Working in single-message mode.
With reactions enabled, each startup receipt gets its own queue position (018 limits).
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
Discord still registers the scan with startup restore and keeps the configured
30-second wait. Replies remain recorded while a scan runs, but cannot advance
history cursors until the scan finishes without fetch errors or hitting either
limit. A failed or cancelled scan therefore leaves the next scan's window intact.
The global candidate budget excludes confirmed replies and Hermes's own posts.
A full history page still blocks cursor movement because it can hide older input.
Remove this guard when upstream preserves coverage across incomplete scans.
See `tests/gateway/test_discord_missed_message_backfill.py`.
Touchpoints: gateway/platforms/base.py, gateway/run_inbound.py, gateway/run_startup.py
and plugins/platforms/discord/adapter_reactions.py. Tests in
tests/gateway/test_discord_receipt_reactions.py cover parked and late-flushed
inputs, internal resume, shutdown, lost adapter and fresh-adapter recovery.
Rollback: revert the startup receipt changes.

Approved on 2026-11-21: consecutive queued Discord turns in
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

The 2026-11-18 decision excluded broader turn-lifecycle changes. Prior approval
for exact input and cleanup ownership did not extend to that port. See the
[retired lifecycle design](PATCH-ARCHIVE.md#017-turn-ownership-and-restored-captions).
Heartbeat callback wiring and the command acknowledgement for `/steer` remain native.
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
to delete). It gets a 60-second grace period, then cleanup deletes a late arrival or cancels the send.
The session authority's drain
(`fire_post_delivery`, `_run_own_post_delivery`) now reports its delivery verdict through
`delivery_confirmed` (False when the reply failed/was refused, the turn was never committed, or
it was cancelled; None when none was owed), so refused delivery keeps progress there as in the
adapter path. Turn-context readers of `progress_compositor_mode` default to "off" when the context has
no such field, so duck-typed contexts in stock tests keep stock (uncomposed) behavior; a timed-out
initial send is only freed by `settle()`, which the pending-send test asserts.
This remains fork-specific progress behavior, not a stock-upstream defect.

## HERMES-FORK-042: Idle Discord messages start in send order

Live non-command messages in the same Discord conversation hand over in receipt order.
Downloads in separate messages run in parallel. An idle photo reserves the existing burst
before download and claims any text still batching. Compatible same-sender inputs arriving
during preparation join it. The idle batch closes as soon as all members are ready, with
the existing hard cap on membership. Commands such as `/stop` and the missed-message scan
bypass the live predecessor wait.

After the authenticated read, Discord's existing guarded URL fallback can still supply the
bytes. If an image is unavailable, refuse the entire reserved group and ask once for all
photos and accompanying messages. A separate group keeps its place. When missed-message
recovery is enabled, a successful notice marks every refused ID as `responded` so
recovery skips those messages. All images in one message share 120 seconds of preparation
time, including retries. Other attachments can delay handover without spending that budget.
An uncached CDN URL is insufficient for native admission. A missing
local file or a batch above the native media size cap gets a capture-specific resend notice.
Trust and role refusals stay generic.

The first message of an idle chat starts in the background, so a burst sent after it also waits
until that first message is queued. Without this, `display.busy_text_debounce_seconds: 0`
lets the second message be queued first. Adapters with a serial receive loop are unchanged.

Limits include images identified by Discord MIME type, messages already received before
handover, and a working connection for the notice. Preparation remains in memory.
Approval for ordering, 2026-12-23. Touchpoints include plugins/platforms/discord/{adapter,
adapter_reactions}.py and gateway/{session_ingress,session_ingress_media,session_ingress_burst,platforms/base}.py.
Tests in tests/gateway/test_discord_intake_order.py cover ordered bytes, waiting text,
partial downloads, refusal and retry. Retire together once upstream orders overlapping
intake and refuses incomplete photo groups before admission.

## HERMES-FORK-018: Discord receipt acknowledgement and merged-message identity

[`92e13d426f`](https://github.com/ElliotDrel/hermes-agent/commit/92e13d426f990155b9a4789cbad4a78ae71c235b) · [`caa92dc7ce`](https://github.com/ElliotDrel/hermes-agent/commit/caa92dc7cec9eef6faf26a10fdb0e3ca12d6c5a6) · [`03d56c977d`](https://github.com/ElliotDrel/hermes-agent/commit/03d56c977d6f99defe75cc4b8fb4ddb2bbf224bd) · [Regression check](tests/gateway/test_discord_receipt_reactions.py)

Queue text and a slow attachment, then reconnect. Retire when native receipts, order, reply
targeting and recovery preserve every merged ID.

Outside startup restore (017), idle Discord messages use the existing 0.6s text
batch with no reactions, in send order (FORK-042). Busy same-sender user messages merge across text, images, captions and other
attachments through the existing sliding busy-burst window (closed early once the conversation
goes idle, FORK-036). Configure `display.busy_text_debounce_seconds: 15` and
`display.busy_text_hard_cap_seconds: 3600`.
Busy receipts reserve ordered membership in the existing burst holder before downloads and
restart its sliding timer immediately. Admission waits for every reserved input to prepare
(or drop), preserving receipt order even when downloads complete out of order.
A merged turn keeps one quote (`reply_to_*`), so replies to different messages become separate turns
in order, and a plain message joined by a reply takes its quote. Ported from upstream a577a59ab5d and
766d491e9ae, with 85a11fa257f, 467c1f492bb and 0dc620c49e1 for the runner-less fallback.
Drop these ports when upgrading past them, retaining merged IDs and requiring the same
ID and text as inbound quote injection. The fork chooses the batch and its number on
receipt, so the reservation stub carries the quote (`DiscordAdapter._reply_context`, also used for the
final event) and `_fits` compares every message the batch still holds, not only its head; a dropped
reply stops counting. Both busy Discord reservations and Discord's 0.6s idle batch split
conflicting quotes. Other platforms keep their existing idle batching. Shared sources can
identify the sender on the event. Discarding a debounce buffer clears receipts for every
turn waiting behind it too. Retire these changes when upstream preserves quotes at receipt
and in idle Discord batches, recognizes event authors and drops all buffered receipts. A reply whose
quoted text Discord does not provide carries no quote, as before, and never splits a batch.
Each burst commits as one FIFO turn. Since
[#41](https://github.com/ElliotDrel/hermes-agent/commit/1971c16addef37b766c8c4e3150702183a8714c0),
only the shared busy-burst holder groups messages under one number. The
[receipt display](plugins/platforms/discord/adapter_reactions.py) assigns a
separate position to each queued receipt without a holder, including during
startup restore. Check the [queue header](tests/gateway/test_discord_progress_header.py)
against the numbers on two messages in one burst and a third in the next.

With `discord.reactions` enabled, waiting messages show ⏳ and positions
1️⃣ through 🔟. Later positions show only ⏳. Closing a burst removes its ⏳.
Turn start or drop clears its remaining marks. New batches restart at one
when no numbered messages remain. Display work stays detached and bounded.
The adapter sends no working or outcome emoji reactions.

`MessageEvent.absorbed_message_ids` (ordered, deduped, head included, set only when
more than one) is appended by `absorb_turn_input`, so every merge site carries it, and
is persisted in the durable ingress envelope only when more than one (single messages
keep their fingerprint; old rows load with none). Discord replies anchor to the latest
id unless `reply_anchor_override` exists. The model-facing triggering line names the
latest id and, only for merged turns, appends "(merged N messages)". Recovery rows of
every absorbed id are marked with the turn's outcome.

The 2026-11-17 change-specific manual override covered merged-message identity
and the model-facing triggering line. The revised queue was approved on 2026-11-21.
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

## HERMES-FORK-040: Retry the saved queue when primary Discord reconnects

When the primary Discord adapter reconnects, the gateway calls `recover_after_late_connection`
just as it does for Relay. A message saved before the disconnect can now start without
waiting for a gateway restart.

This only recovers messages already in the durable queue. Text still in memory and messages
with unfinished attachment downloads can still be lost. Reconnecting a secondary profile's
own Discord adapter does not trigger this retry.

The owner approved this narrower scope on 2026-12-25. The reconnect condition lives in
`gateway/run_adapters.py`. The recovery description and log message in
`gateway/session_native_recovery_routes.py` apply to both platforms.
`tests/gateway/test_discord_reconnect_recovery.py` checks that one saved message runs once
after reconnect with the missed-message scan disabled. To roll back, revert the full change from PR #46.
Remove this fork change when upstream retries saved native admissions on primary Discord reconnect.

### Confirmed Discord admission failures

With missed-message recovery enabled, a finished connector or storage failure
triggers a read of the owning native store. Only a verified absence can request a
resend online or mark the affected IDs for history recovery offline. If preparation
fails or is cancelled on a first scan, the adapter releases the in-memory claim
so the next scan can process that input. After handoff, a lost receipt or cancelled
waiter leaves the original claim in place. Saved work stays in the native FIFO.

The existing Discord ledger stores the route and connector fingerprint in a
nullable `retry_route` column. The scan looks up missing IDs within the configured
window even behind a newer reply or a full history page. Current access checks,
route checks, conversation controls and attempt limits still apply. Completing
an older input cannot rewind the cursor. Ledger retention remains 30 days.

Live messages reserve receipt order before checking the ledger. A known miss is
`retrying` only during preparation. Cancellation or adapter replacement releases
that reservation without resetting the attempt count. Handoff ends this protection
before native writes can begin. A stop blocks a waiting retry. When a photo group
is refused and its resend notice fails, the group IDs become known misses.

Recovery needs a readable ledger and accessible Discord history. This does not
cover a hard crash before a failure is recorded, or reconstruct an unsaved batch
as a single turn. Remove the fork change when upstream handles verified misses
and competing live/history claims. See `tests/gateway/test_discord_reconnect_admissions.py`.

## HERMES-FORK-021: Scoped Discord session messages

[`0a984543ff`](https://github.com/ElliotDrel/hermes-agent/commit/0a984543ff095af2c46897ca6fa1c5ead32e1744) · [Regression check](tests/gateway/test_session_messaging.py)

Send to busy, idle and cross-profile routes. Retire when native messaging enforces ownership,
FIFO order and reply budgets.

An owned Discord turn can send_session_message to an existing conversation of
the same user/profile. Reuse native route resolution, adapter admission and busy
FIFO. Process-local capability supplies identity, generation and shared chain
budgets; tool arguments cannot forge them. Existing routes only, no direct history
writes or bot self-message bypass. Peer content cannot authorize gateway control.
Other transports and delegated/background execution receive no capability.

v0.23.2 transfer: a change-specific manual override was granted on
2026-11-17 for re-porting this settled behavior after a per-intent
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

[`fc51dc72f6`](https://github.com/ElliotDrel/hermes-agent/commit/fc51dc72f66c03cbe43cf0be4bf9a2697f770a88) · [Regression check](tests/gateway/test_discord_free_response.py)

Compare `/drafts: notes` with `drafting`. Retire when native dispatch, backfill and reply
previews all enforce the same boundary.

Ignore explicit draft/drafts markers (optional slash; whitespace or colon boundary)
before dispatch, history backfill and reply previews. Unrelated words remain input.
Decision 54 extends the same fixed markers to each forwarded snapshot. Skip its
text and attachments before media collection. Keep public snapshots and the sender's
own caption and files. A draft-only forward starts no turn, including during recovery.
Touchpoints: `plugins/platforms/discord/adapter_drafts.py` (`is_discord_draft_message`);
`adapter.py` `_handle_message_dispatch` (live and recovered messages),
`_fetch_channel_context._keep` and the reply-preview read. No configuration,
schema, stored history, prompt or cache change.
Approval (protected inbound path): a change-specific manual override was granted on
2026-11-17 for re-porting this settled behavior onto v0.23.2 after a
per-intent assessment of model-facing effect, failure mode and rollback.
Residual risk: a message intentionally starting with the word "draft" is never seen.
Retire 002 when upstream covers the same markers across live and recovered messages,
forwarded text and files, history and reply previews. Roll back the forward filter
independently by reverting the decision 54 commit.
v0.23.2 verification: test_discord_free_response.py and test_discord_connect.py, 65
passed, 0 failed, exit 0 (live and recovered dispatch, backfill, reply preview, markers).

## HERMES-FORK-012: Semantic titles and Discord rename

[`54f960b129`](https://github.com/ElliotDrel/hermes-agent/commit/54f960b129dafa915044f5cbf2fb54707c27ba30) · [Regression check](tests/gateway/test_rename_command.py)

Try both rename forms mid-turn and refuse the acknowledgement. Retire when native titles and
confirmed edits preserve the same input and ownership rules.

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

The protected override covered the rename transaction only.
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

v0.23.2 transfer: a change-specific manual override was granted on
2026-11-17 for re-porting these settled behaviors after a per-intent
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

A separate approval covered always-on acknowledgement only.
An admitted native thread rename reads the current visible name and sends a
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

[`f9d13bcdab`](https://github.com/ElliotDrel/hermes-agent/commit/f9d13bcdabaa4fea100c2e2bf60b5a24517642b0) · [`d14fac01c2`](https://github.com/ElliotDrel/hermes-agent/commit/d14fac01c2948332570c1f3ce7cb5d86ab78bcce) · [Regression check](tests/gateway/test_discord_slash_commands.py)

Compare manual, tool, auto and handoff threads. Retire when native defaults, overrides and
requester membership agree across all four.

Manual /thread and Discord-tool creation default to `10080` minutes. Auto and
handoff threads use `discord.auto_thread_archive_duration` (config.yaml, bridged into
adapter `extra` by `_apply_yaml_config`), validated against Discord's 60/1440/4320/10080
and falling back to `10080` when unset/invalid. Preserve shared public-thread creation
and requester membership.
Touchpoints: `plugins/platforms/discord/adapter.py` (`DEFAULT_THREAD_ARCHIVE_MINUTES`,
`_auto_thread_archive_duration`, slash/`_create_thread` defaults, auto and handoff
creation), `tools/discord_tool.py` (create_thread default and schema description).
Documented in `website/docs/user-guide/messaging/discord.md` (`discord.auto_thread_archive_duration`).
The 2026-11-17 change-specific manual override covered the tool schema
and default (`1440` to `10080`), the configuration reader and thread defaults.
Residual risk: the discord tool description text changes the cached prefix once at
activation, and the model may now pick 10080 by default. Rollback: revert this commit.
v0.23.2 verification: 90 passed, 0 failed across the five Discord slash/tool/yaml/
auto-thread suites (serial per-file runner); the 1440 literals were at adapter
4468/4753/5283/5384/5396/5504/5517 and discord_tool 379/520/610.

## HERMES-FORK-003: Convergent Discord command synchronization

[`329c8ed8f3`](https://github.com/ElliotDrel/hermes-agent/commit/329c8ed8f38c62ce6de3e72a2a43faaa9b06ba9d) · [Regression check](tests/gateway/test_discord_sync_install_defaults.py)

Sync twice with inherited defaults, then change an explicit install type. Retire when only the
explicit change writes to Discord.

Native safe synchronization treats unspecified installation types as Discord-owned
application defaults. An API-populated default must not trigger delete/recreate.
Explicit installation types, contexts and other managed fields remain compared.
Native fingerprint persistence, pacing, `429` cooldown and timeout policy stay intact.
The comparison lives in `plugins/platforms/discord/adapter.py`.

## HERMES-FORK-057: Recover the task list after compaction and restart

Fresh agents use the session resume lookup for saved Todo results when the
store supports it. Unsaved results win even if their revision restarted at 1.
Workers without the lookup replay history. For a paired compaction placeholder, `hermes_state_todo.py`
reads the bounded original by session, message UID, tool name and call ID.
Rank copies by the first occurrence of their message UID in the resume lineage,
so a reinserted first turn cannot outrank a later clear or completion.
An unavailable original blocks older plans. No separate snapshot is written.
Undo and compression lineage follow resume rules.

Remove when upstream restores both shortened and summarized results after
agent eviction and passes `tests/agent/test_todo_compaction.py`, including
revision resets, later completions, undo and rotating sessions.

## HERMES-FORK-027: Compaction recovery and canonical usage continuity

[`6b16c16488`](https://github.com/ElliotDrel/hermes-agent/commit/6b16c16488d10d927ad367baa14e6c87109a1b3b) · [Regression check](tests/agent/test_compaction_recovery_anchors.py)

Reload unchanged wire text with a different display copy, then edit an earlier priced row.
Retire when only the edit invalidates the native anchor.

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

Touchpoints: `agent/usage_anchor.py` (`message_fingerprint` projects a copy through
`substitute_api_content`; `api_content` dropped from `_FINGERPRINT_KEYS`).
Upstream v0.23.2 already carries the priced-prefix digest (`base_prefix_fp`,
`_priced_prefix_fingerprint`) and persistence, so only the fingerprint delta is ported.
Approval: a change-specific manual override was granted on 2026-11-17
to re-port this settled behavior onto v0.23.2 after a per-intent
assessment of model-facing effect, failure mode and rollback. Residual risk: the
fingerprint change only affects local token accounting and alters no provider payload
bytes. Rollback: revert this commit.
v0.23.2 verification: test_compaction_recovery_anchors (14), test_usage_anchor, anti_thrash,
infinite_compaction_loop, turn_context_compaction, split_turn, mid_turn_compaction: 70 passed
in total, 0 failed.

## HERMES-FORK-028: Inert pinned staging and explicit user activation

[`cda9745820`](https://github.com/ElliotDrel/hermes-agent/commit/cda9745820f3598c4e9e8f61d103f83b4c6eb878) · [`c63f73c1a7`](https://github.com/ElliotDrel/hermes-agent/commit/c63f73c1a7cd331432f9437f47afc8b19d728adc) · [`2a0ae85851`](https://github.com/ElliotDrel/hermes-agent/commit/2a0ae85851eced088ab43908341de2ed66a80a0e) · [Regression check](tests/hermes_cli/test_update_pin_stage.py)

Stage on a disposable install and fail promotion before launch. Retire when native staging
preserves the exact pin, extras, explicit activation and safe recovery.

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
gateway through `update_pin_stage_recovery.start_gateway`, also used by recovery.
It tries the registered service and falls back to native start when unavailable.
Native start itself now prefers a verified, enabled task (035). The rendered
launcher handles watchdog relaunches (038). All readiness checks run in the fresh promoted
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
The change-specific override covered this preflight fix after review of the self-query deadlock.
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

v0.23.2 re-port. Authorization: a change-specific manual override, granted
2026-11-18 after the re-port assessment, to carry the settled 001/016/028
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

The 2026-11-19 outage exposed two independent risks. PM defaults omitted an
installed messaging extra, so the promoted gateway could not load Discord.
Elevated staging left files unreadable by normal processes (`WinError 5`).
Staging now derives the active install's features read-only (PM's recorded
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
deployment. Approval on 2026-11-19 covered the outage fixes only.

## HERMES-FORK-030: Truthful delegated process completion ownership

[`81d6fee92f`](https://github.com/ElliotDrel/hermes-agent/commit/81d6fee92fd8638ab2d4b989ac778112745ba988) · [Regression check](tests/gateway/test_completion_current_route_history.py)

Complete a child process after route rotation. Retire when upstream protects the current
conversation and reports suppression separately from watcher state.

Stable v0.23.2 includes the shared ownership checks from upstream
[#132827](https://github.com/NousResearch/hermes-agent/pull/132827). Preserve its
durable `internal_notification` delivery, claims, retries, user boundaries and
generation checks. The fork retains current-route protection and accurate receipts.
Real delegation and closeout results remain exempt.

The terminal result now reports armed notification intent separately from current
child-policy suppression; it no longer claims notification is disabled while a
watcher is armed. Enabled child policy remains enabled. Child teardown and explicit
handoff rules remain native. A current human route on a former worker is authoritative,
even with malformed historical provenance: own/descendant completions stay there;
parent/sibling completions cannot switch away and end that conversation. No rename,
historical repair, prompt/schema/provider-policy change or production migration.

The protected approval covered ownership, timing and the model-facing terminal result.
Risk: legitimate cross-boundary completions are conservatively dropped rather than
rewriting an already-affected route; durable delegation records remain readable.
Deterministic offline evidence cannot prove all model behavior or live transport.
The 2026-11-17 change-specific manual override covered only the existing
route and receipt changes (`496866cebc` and `ef7f73edd8`). Missing current rows
remain retryable. Unreadable provenance blocks parent and sibling delivery.
Touchpoints include
gateway/run_notifications_ownership.py (`_lookup_completion_owner` refuses to switch
away from a former-worker current route; upstream moved it out of run_notifications.py),
tools/terminal_tool_background.py (`notification_suppressed`, live-policy `subagent_note`,
`heartbeat_ignored`, heartbeat armed only when the policy surfaces), tools/terminal_tool.py
(promoted-note receipt no longer promises delivery under suppression). Roll back by reverting 030.
v0.23.2 verification: 202 passed, 0 failed,
exit 0 across 11 files (async_delegation_session_binding, background_process_notifications,
completion_owner_retry, completion_current_route_history, completion_admission,
completion_delivery, completion_session_boundary, completion_ownership_proof,
terminal_child_notification_state, terminal_watcher_arming, subagent_process_handoff);
the old gateway/agent runtime_notification_bridge suite does not exist on v0.23.2.

Exercise explicit background launch and foreground promotion through registered
terminal dispatch. A promoted child under suppression must never promise delivery.

Foreground yield now shares the launch receipt after the registry adopts the
running command. Unsupported sessions get poll/wait guidance. Child suppression
leaves the watcher armed for handoff. Remove this receipt adaptation when
upstream covers launch, timeout promotion and yield (see upstream PR #141731).

For fast exits, the registry claims notification publication under its lock.
Arming after exit queues the missed completion and updates the retained result.
Wait guidance checks caller eligibility and ownership before promising delivery.
Drop these backports when the fork includes upstream 4c4dd17cf72 and 26792e46ce9
(launch and retained results) and abb9d7a5449 (wait guidance).

Keep the remaining adaptations until upstream gates launch, yield and repeated
polls on the same delivery capability, restores armed watchers after restart,
serializes watch promotion with exit, and gives one wait instruction even when
automatic promotion is disabled. For a finite CLI turn with a local gateway
route, keep the completion watcher so a result arriving after CLI exit is
saved as a session note. Wait or poll before ending the turn if the result
is needed now. Finite turns without a route stay unarmed. Refresh the running
checkpoint after arming to retain the notification flag and watcher route.

## HERMES-FORK-029: Preserve root-union tool fields

[`3859041c75`](https://github.com/ElliotDrel/hermes-agent/commit/3859041c75108e9377d6e0e1b18000ddfeeaa462) · [Regression check](tests/tools/test_root_union_schema_visibility.py)

Describe a root union and dispatch a renamed argument. Retire when native discovery and
dispatch preserve fields, wire names and valid strings.

Before removing unsupported root `anyOf`/`oneOf`, project inline and locally referenced branch fields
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

The change-specific override covered field loss between raw MCP schemas,
sanitization, model definitions and `tool_describe`. It authorized the shared
schema fix in place of a server-specific workaround.
Protected impact: model tool-schema bytes and cached definitions change. Projection
is permissive and drops branch correlations; original handlers enforce alternatives.
Deterministic checks cannot prove every model behavior safe.

Root-union branches that are local `$ref`s are resolved against the root schema
(`resolve_local_schema_ref`) before projection, so model exposure and the matching
reversal see the referenced fields; one small regression test covers it (review fix).

The 2026-11-17 manual override covered only the settled behavior on v0.23.2.
The schema-only MCP fixture checks all five fields through the registry, cached
and uncached model definitions, `tool_describe` and original server validation.
The dispatch fixture covers raw fragments, nullable discriminators, native and
encoded arrays, ambiguous strings, nested renames and collisions. The local
reference regression covers a root branch that points into `$defs`.

Earlier [review](https://github.com/ElliotDrel/hermes-agent/pull/1) found lost
boolean coercion, a missed nullable discriminator, array item keys left in
model spelling and unwanted parsing of JSON-looking strings. Preserve each
case when comparing upstream. The original transfer recorded one definition
cache failure and two environment failures that also occurred on the base.

`unrename_tool_args` and `coerce_tool_args` retain upstream local reference
handling. Without a root union, projection leaves the schema untouched.
With one, normalization can still invalidate a path through a property's own
union. There is no general reference relocation, branch-local definition
hoisting, `allOf` field extraction or general schema validator.
Rename evidence does not evaluate patterns,
ranges or branch correlations and uses native values, not speculative coercion.
Schema-guided JSON-container parsing precedes reversal. Ambiguous renames may fail
server validation rather than guess; mixed/opaque projected types stay uncoerced.
Array-arm selection uses native container type evidence only; it does not evaluate
whole-array constraints or correlations, or add tuple or `prefixItems` support.
An existing item combinator is retained rather than overwritten by an arm combinator.
Container decoding reuses the existing schema walker; no combinator resolver for
deeper JSON-encoded elements/subfields is added. JSON-looking scalar strings are
only decoded in dispatch where the model schema permits the corresponding container
kind and explicit type evidence rules out a string interpretation. Opaque arms
conservatively block decoding; full constraint satisfiability is not evaluated.
Nullable-single-survivor handling and definition-cache policy remain native.

Rollback by reverting the projection and matching argument handling together.
