# Retired Hermes customizations

These are design notes, not active requirements. Elliot selected these retirements
during the October 2026 stable-based cleanup, or on the date an entry gives. Do not restore them automatically.
Active behavior belongs in PATCH.md. This file contains no code, patch payloads or
recovery-commit inventory; reconsider the intent against current Hermes before
implementing anything again. Existing historical backups are left untouched.

## 001 / 016: Previous updater implementations

**Intent:** Preserve custom features across stable updates and report results in Discord.
**Previous design:** Custom update hooks and workspace installation helpers coordinated
candidate checkouts, dependency snapshots, gateway shutdown, recovery, audit checkpoints
and publication. Earlier notification routing could retain a previous update thread.
**Retired because:** Multiple owners of installation and recovery made updates harder
to understand and maintain. Old CLI interception also displaced native updater behavior.
**Replacement:** A two-branch Git preparation workflow, review in the current Discord
thread, and native Hermes installation/drain/restart. Current replacements retain IDs
001 and 016 in PATCH.md; their behavior is not retired.

## 003: Previous Discord command-sync policy implementation

**Intent:** Avoid repeated command registration on reconnect and let legitimate paced
reconciliation finish without exhausting command-management limits.
**Previous design:** Startup-only policy, application-scoped convergence state, resumed
incomplete reconciliation and per-request deadlines around command fetch/mutations.
**Retired because:** Stable already implements much of the convergence and rate-limit
handling. Reimporting the full older mechanism would duplicate it.
**Replacement:** Diagnose the remaining timeout on stable and retain only a demonstrated
correction under active 003. This archives the former implementation, not its intent.

## 004: Discord auto-thread rate limits

**Intent:** Stop extra Discord requests and repeated error notices while thread creation is rate limited.
**Previous design:** A `429` on thread creation started a cooldown for the parent channel. The seed
fallback and retry were skipped, a false seed message was deleted, and only the first message
per cooldown got an error notice; later ones were dropped without a word.
**Retired because:** For an ordinary rate limit, discord.py already waits the time Discord asks
for and makes up to five tries before an error reaches this code. It raises at once instead when the
wait exceeds a configured `max_ratelimit_timeout` (Hermes sets one only during command sync).
The cooldown mostly added a way to lose messages silently.
**Replacement:** Native behavior: seed fallback, one retry, then a visible notice for every message
that got no thread. Retired by the owner on 2026-12-23. Reconsider only if repeated notices or
leftover seed messages are seen in practice.

## 006: Windows venv path overlay

**Intent:** Make gateway dependencies importable on Windows.
**Previous design:** Added the venv site-packages directory to the generated VBS
launcher's PYTHONPATH, alongside the native virtual-environment interpreter.
**Retired because:** Native Hermes already selects the venv interpreter, and the current
gateway loads its dependencies and MCP tools. Reconsider only if an actual supported
launcher path reproduces missing imports; do not add an overlay preemptively.

## 008: Restricted Discord cron continuation targets

**Intent:** Prevent a continuable cron job from unexpectedly opening its own thread.
**Previous design:** Additional create/update validation and tool guidance required an
explicit numeric Discord thread destination for session attachment. Ordinary channel
delivery remained non-continuable. Numeric validation did not prove a target's type.
**Retired because:** Elliot chose native cron targeting behavior. Reconsider if implicit
continuation threads again conflict with the intended workflow.

## 009: Strict auxiliary discovery override

**Intent:** Keep auxiliary model work on the selected provider chain.
**Previous design:** An additional configuration switch stopped credential discovery
after configured auxiliary/main/fallback routes were exhausted.
**Retired because:** Stable already prevents unrelated discovery when a main provider
is explicitly selected, as in this installation. Reconsider the uncovered auto/unselected
provider case only if this installation starts using it.

## 010: Separate cron runtime directory

**Intent:** Separate authored cron definitions from mutable scheduler data.
**Previous design:** Redirected jobs, ledgers, output, SQLite stores, locks and telemetry
under cron/runtime, with migration and backup/restore adaptations across scheduler modules.
**Retired because:** The folder split required substantial storage and migration changes.
Native cron layout is simpler and was deliberately restored. Do not move existing stores
back merely because these notes describe the old organization.

## 011: Special Bash selection for Windows cron

**Intent:** Avoid launching WSL Bash with native Windows script paths.
**Previous design:** Shell-script cron reused the local terminal's verified Git Bash
resolver and rejected System32/Sysnative launchers.
**Retired because:** Elliot chose not to carry it; no current failing shell-script job
was established during review. Reconsider on a reproduced cron interpreter mismatch.

## 014: Additional Chrome real-profile attachment behavior

**Intent:** Safely reuse browser profiles and recover from wrapper attachment failure.
**Previous design:** The remaining custom difference allowed visible headed launches
and used a verified direct-CDP connection when wrapper attachment failed. Profile-copy
isolation and endpoint verification already exist in stable.
**Retired because:** Elliot now uses a different Chrome extension and its customizations.
Do not restore the older browser path without confirming it is still the desired workflow.

## 019: Codex model catalog and context fidelity

**Intent:** Use account catalog context limits, with current-client discovery and a
conservative fallback when discovery fails.
**Previous design:** Adjusted catalog request version preference and model metadata
fallbacks, letting live catalog information take precedence.
**Retired because:** Selected stable already contains equivalent behavior. No local
implementation remains necessary; independent compression preferences are unaffected.

## 020: Heartbeat time windows and timestamps

**Intent:** Run conversation heartbeats only within selected daily local-time windows.
**Previous design:** Extended native heartbeat parsing and persisted state with windows,
IANA timezone and optional current-time text. CLI/gateway admission rechecked the window
before execution, with existing scheduling and queue priority preserved.
**Retired because:** Elliot chose native heartbeat behavior for this setup. Reconsider
only when windowed conversation check-ins are wanted; no separate scheduler is needed.

## 022: Restore paired task snapshots across turns

**Intent:** Recognize the registered todo name, legacy alias and single-call native
tool_call bridge when restoring task state.
**Retired because:** Absorbed upstream in v0.23.2 (`tools/todo_tool.py`
`TODO_LEGACY_ALIASES`, `is_todo_tool_call`, consumed by `run_agent.py` and the TUI).
Elliot approved retirement during the November 2026 v0.23.2 transfer.

## 024: Keep Windows updater lock checks lightweight

**Intent:** Inspect the parent update lock without importing messaging dependencies.
**Retired because:** Absorbed upstream in v0.23.2: `hermes_cli/update_lock.py`
`_pid_alive` already uses the dependency-free early-recovery PID probe.
Elliot approved retirement during the November 2026 v0.23.2 transfer.

## 025: Avoid premature HTTP imports and report failed updates

**Intent:** Build the Codex response-cap stream lazily; keep failed optional-backend
refreshes reported as incomplete.
**Retired because:** The Codex stream is built lazily upstream (`auth_codex.py`
`_capped_byte_stream_class`). The refresh/banner half targeted `update_cmd_deps.py`,
which upstream deleted when it moved marker handling into `venv_sync.py`. Elliot
approved retirement during the November 2026 v0.23.2 transfer; reopen only if a
failed backend refresh is observed reporting success.

## 018 (design 1): Fixed Discord composition window

**Intent:** Make busy Discord messages from one sender run as one turn, with visible
acknowledgement, without losing any of them.
**Previous design:** A fixed 30-second composition window reserved one FIFO position and
grouped same-sender text, sealed by re-fetching each message for edits; a waiting reaction sat
on the last message only; later parts hardened ownership, capacity refusal and graceful-restart
draining around that window.
**Retired because:** Stable v0.23.2's durable authority FIFO already provides truthful
admission, capacity refusal and restart persistence, and the fixed window delayed answers by up
to 30 seconds. Elliot replaced it on 2026-11-17 with receipt acknowledgement and merged-message
identity (active 018); stable's configurable burst debounce is kept as is.

## 026: Runtime work notifications at the active parent boundary

**Intent:** Deliver delegated-work completions and progress to a running parent agent
without waiting for its turn to end.
**Previous design:** Completions entered the running parent's steer buffer and its
post-tool/pre-request drains (idle parents used the native wake path), with
process-local provenance stamping, typed mixed-buffer parts, atomic finalizer admission
and runtime-only handoffs that never borrowed human authority.
**Retired because:** Elliot retired it on 2026-11-18. Stable v0.23.2 delivers delegated
completions as durable FIFO `internal_notification` turns after the current turn; the
accepted tradeoff is that a completion no longer steers a parent mid-turn. Reconsider
only if that delay is observed to hurt real work.

## 029: Root-union field projection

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
