---
sidebar_position: 17
title: "Session Heartbeats"
description: "A recurring prompt that re-enters your current session whenever it's idle — /heartbeat every 10m Check the deployment."
---

# Session Heartbeats (`/heartbeat`)

`/heartbeat` gives the **current session** one recurring instruction. Whenever the session is idle and the interval has elapsed, the prompt fires as a normal user turn — same conversation, same context, same prompt cache.

```
/heartbeat every 10m Check the deployment and report meaningful changes
```

Inspired by Prime-Agent's `/heartbeat`. The Hermes adaptation keeps the strict message-flow invariants: the heartbeat is injected only between turns (never mid-run), as a plain user-role message.

## Heartbeat vs cron: which one do I want?

They look similar but serve different jobs:

| | `/heartbeat` | [`hermes cron`](./cron) |
|---|---|---|
| Runs in | **This conversation** — full context, memory of the discussion | A fresh isolated session per tick |
| Survives process restart | State survives (SessionDB); gateway watches resume automatically after restart | Yes — fully durable scheduler |
| How many | One per session | Unlimited jobs |
| Best for | "Keep an eye on X *in this thread* while we work" | Standing jobs, reports, watchdogs, deliveries |

Rule of thumb: if the recurring prompt needs the conversation's context, use `/heartbeat`. If it's a self-contained job, use cron.

## Commands

| Command | What it does |
|---|---|
| `/heartbeat every <interval> <prompt>` | Set (or replace) the session's heartbeat. Intervals: `90s`, `10m`, `2h`, `1d` (minimum 60s). |
| `/heartbeat every <interval> --gate <script> <prompt>` | Gateway chats only: run a script before each tick; the turn is skipped when the script prints `{"wakeAgent": false}`. |
| `/heartbeat` or `/heartbeat status` | Show the heartbeat, its interval, and time to next fire. |
| `/heartbeat pause` | Stop firing without clearing. |
| `/heartbeat resume` | Resume (re-anchors the timer — no instant stale fire). |
| `/heartbeat clear` | Remove the heartbeat. |

`/hb` is an alias. Works on the CLI, the TUI / Desktop app, and gateway platforms (on Slack, use `/hermes heartbeat …`).

## Skip turns with a gate script (gateway chats)

To check a build every five minutes and wake the conversation only when a result is available, save this as `scripts/build.py` under the owning profile's Hermes home:

```python
from pathlib import Path

result = Path(__file__).with_name("build-result.txt")  # next to this script
if not result.is_file():
    print('{"wakeAgent": false}')
    raise SystemExit(0)
print(result.read_text(encoding="utf-8"))
```

```
/heartbeat every 5m --gate build.py Summarize the build result and clear this heartbeat
```

Gates work only in messaging-gateway chats (Discord, Telegram, …), and only an explicitly configured gateway admin can set one. The CLI, TUI and Desktop refuse `--gate` and leave the current heartbeat unchanged; an ungated `/heartbeat` works everywhere as before. Use a single-token path under the owning profile's `scripts/` directory, and only trusted scripts. The [cron script runner](./cron) applies its interpreter, environment and redaction rules. Heartbeats cap execution at 10 seconds or the configured cron timeout, whichever is shorter, and the script never blocks the gateway.

- Exit `0` with `{"wakeAgent": false}` as the last non-empty stdout line spends the tick silently. No model call runs and there is no immediate retry.
- Any other successful output starts a normal user turn with up to 8,000 characters of redacted stdout appended, including any `wakeAgent: true` line. Empty stdout also starts a turn.
- A nonzero exit, crash, missing or blocked script, launch failure or timeout starts the turn with a fixed error note. Script diagnostics stay out of the prompt; the gateway log records the reason, and the script's own output only at debug level. Output blocked by cron's injection scanner is replaced with the same note.

`/heartbeat status` shows the gate. The count (`fire_count`) includes silent skips. The gateway poller starts the script on a due tick and acts on the result at a later poll; a result more than two poll intervals old, or for a schedule that has since changed, is discarded and the script runs again before a tick is spent. A viewer (TUI or Desktop) attached to the session never runs a gated tick: the gateway still does, once, with its gate. While `hermes pause` is on, the script does not run and the tick stays due. The gate follows the session through compression. Set a new heartbeat without `--gate` to remove the condition.

## Behavior details

- **Idle-only.** A heartbeat never interrupts a running turn. If the agent is busy when the tick comes due, it fires at the next idle poll. In the gateway, an idle watched session wakes proactively; no new inbound message is needed.
- **Missed ticks coalesce.** If the session was busy (or the process wasn't running) through several intervals, you get **one** heartbeat turn, not a backlog. The timer re-anchors on every fire.
- **User messages win.** A queued user message always takes priority; the heartbeat waits for the input queue to drain.
- **Owned by the surface that set it.** A heartbeat set from a messaging chat fires from the gateway and replies into that chat even while the same session is open in the TUI / Desktop app; the viewer never claims the tick.
- **Cache-safe.** The injected prompt is an ordinary user message. No system-prompt mutation, no toolset change.
- **Gateway recovery.** Startup restores active heartbeats using the current persisted conversation and thread routing, in the owning profile. Each poll retries recovery after temporary storage failures or adapter downtime; paused and cleared heartbeats and suspended conversations do not restart. No new chat message is required.
- **Persistence and conversation boundaries.** State lives in `SessionDB.state_meta` keyed by `heartbeat:<session_id>` and follows context-compression session rotations. In the messaging gateway, leaving a conversation through reset, switch, or suspension clears its heartbeat; resuming that archived conversation does not resurrect it. Firing requires the owning process (CLI session or gateway) to be running. An already-admitted gateway tick is checked again after session resolution and before agent execution: it may follow a compression child, but cannot carry its old instruction into a reset or switched conversation. A tick still waiting behind a running reply is dropped when you pause, clear or replace the heartbeat.
- **Execution accounting.** The gateway reserves a due tick after any gate check and before admitting the turn. If that exact attempt ends before entering the agent runner (including cancellation or a routing, authorization, emergency-stop, or preparation rejection), it refunds the tick unless the schedule has since changed. Once the agent runner is entered, the fire remains counted even if execution fails or is interrupted. This count is **not** proof of a successful model response or outbound delivery; abrupt process death can prevent the refund callback.
- **Quiet when there is nothing to say (gateway).** A scheduled heartbeat turn may end with a bare silence marker (`NO_REPLY` / `[SILENT]`): the gateway sends nothing, unlike a human message that returns only a marker (that still gets the visible "try again" notice). While the heartbeat works, no typing indicator, tool-progress, streamed draft or "still working" bubble is posted, and a result it does deliver is routed to the chat/topic without quoting the message that set the heartbeat. Approval prompts and failures stay visible.
- **Don't-invent-work guard.** The injected prompt tells the agent to reply briefly and stop when nothing meaningful changed, so an idle heartbeat doesn't generate busywork.

## Example

```
You: /heartbeat every 15m Check whether the CI run for PR #1234 finished; summarize the result when it does

  ♥ Heartbeat set (every 15m): Check whether the CI run for PR #1234 finished; ...

[15 minutes of you working on other things in the same session]

Hermes: [Heartbeat — recurring instruction, fires every 15m]
  💻 gh pr checks 1234   (1.2s)
  CI is still running (14/37 checks complete). Nothing to report yet.
```

When the answer stops changing, `/heartbeat clear` it — or let it keep watch.
