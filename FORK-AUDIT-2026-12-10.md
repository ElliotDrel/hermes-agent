# Fork audit, 2026-12-10

The fork carries 4,872 lines of runtime code on top of Hermes v0.23.2, but most of what
surrounds it (a 1,071-line ledger, an approval ceremony, a 1,109-line private updater,
39 offer branches, 800 MB of working files) exists only to keep a fork that patches
Hermes core alive, and upstream shipped v1.0.0 two days ago, so the next re-port is due
now and is the cheapest moment to stop patching core.

Method: the [master prompt](https://github.com/ElliotDrel/Fleet-Mgmt/blob/main/master-prompt-fix-any-vibecoded-project.md),
with [BeautifulRust](https://github.com/morganlinton/BeautifulRust) as the code-quality
lens (translated to Python). Scope: `origin/live` versus its base `ae2a81ccc0`
(v0.23.2), not upstream itself. Every claim is marked **PROVEN** (with how) or
**GUESSED** (with confidence). Nothing was changed: this PR adds this file only.

A second, independent analysis by Astra 6 (`gpt-6-astra`) is in
[FORK-AUDIT-2026-12-10-astra.md](FORK-AUDIT-2026-12-10-astra.md). Where the two differ
is in the last section here. **Most urgent finding: item 66.** The fix for the 53 GB
runaway-process incident does not contain Git Bash children, and that is what is running.

## Your real intent

> I want a personal Hermes on my Windows desktop that I talk to through Discord, mostly
> #food-log and one health thread. It should feel instant, never lose a message or any
> session history, be cheap to run, and stay on the latest Hermes without me babysitting
> it. My number one goal is to delete things. I don't want anything custom when config
> will do. And I want to stop being the bottleneck.

Built from 178 human-typed prompts (349 total across 122 Claude sessions, 2026-09-07 to
2026-12-10, newest weighted most). The lines that carry it:

- "My number one goal: to delete things." (12-06)
- "No, no, no, no. I just mean through the config. I don't want to make anything custom." (11-22)
- "I want that working message to post so unbelievably fast... like it was sent in the same millisecond" (11-21)
- "I do not want to delete old sessions in any situation." (11-22)
- "Remove me as the bottleneck by batching decisions and maximizing autonomous execution." (11-21)
- "Please make sure not to over-engineer." (11-20)

Maintaining a fork and getting PRs merged upstream are means, not the goal. Where they
cost more than they return, they should go.

Two places where what you typed and what you want disagree:

- You said "na its ok, skip. well wait till 0.24" (11-22). There was no 0.24. Upstream
  went v0.23.6 (12-01) straight to **v1.0.0 (12-08)**. The wait is over.
- You said you don't want anything custom, and you run 4,872 custom lines. The custom
  code you actually praise is small: the instant Working message, the queue numbers, and
  thread titles.

## Top 5 big-picture things to question

1. **Patching Hermes core at all.** 2,131 of the fork's runtime lines (44%) sit in 37
   `gateway/` core files; only 931 (19%) sit in the Discord plugin. Upstream's own rules
   reject this shape ("plugins that touch core files"; "capability lives at the edges").
   Every release then conflicts: merging `live` into `upstream/main` today gives 33
   conflicts, two of them in files upstream deleted. This one decision is the root cause
   of items 2 to 4.
2. **The private updater (intents 001, 016, 028).** 1,109 runtime lines, 1,524 test
   lines and a 137-line user guide, to install a fork build safely. It is 23% of the
   fork's runtime code and exists only because there is a fork to install. Its first
   live use caused the 2026-11-19 outage (Discord unavailable, files owned by
   Administrators; `PATCH.md:799-818`).
3. **The upstream offer programme.** 39 `upstream/pa-*` branches produced 5 open PRs.
   In 52 days they have 0 maintainer reviews and 0 merges, while upstream merged 4,654
   PRs in the last 30 days and has 34,517 open. One of the five, #141732, is now
   +727,009/−245,205 across 10,205 files and cannot be reviewed by anyone. (One
   behaviour did land through someone else's PR; see item 68.)
4. **`PATCH.md` and the manual-override ceremony.** 1,071 lines and 9,570 words for 20
   intents: one ledger line per 4.5 lines of code. It mentions approval or override 36
   times and quotes test counts 50 times. It is a work journal, not a contract. The
   change skill says to read it in full before any source edit, which is roughly 29,000
   tokens per change. Commit messages and tests already hold the same facts.
5. **Features that nobody uses.** `send_session_message` (intent 021, 290 runtime lines,
   423 test lines, plus a tool schema added to every Discord session's prompt) was
   called 0 times in 136,681 recorded tool calls. Intent 007 adds a field its own
   consumer does not read (`PATCH.md:238-240`).

## Gap list

### Missing

6. **No CI on `live`.** `gh run list --branch live` returns nothing. Fork PRs are checked
   only by review bots (Sourcery, cubic; CodeRabbit skips). Nothing runs the tests
   before code reaches the build you talk to every day.
7. **No plan for v1.0.0.** Nothing in the ledger, skills or branches mentions it.
8. **No usage evidence feeding keep-or-delete decisions.** I had to query the session
   database by hand to learn that 021 is unused.
9. **No live end-to-end proof for the Discord features.** The ledger says so itself
   ("No live Discord", `PATCH.md:168-169`, `344`, `418`). You are the live test.

### What we think we have but don't

10. **"`main` stays exact official stable."** `main` is 983 commits past the v1.0.0 tag
    and 154 behind `upstream/main`. It is an arbitrary snapshot, not a release.
11. **Eight fixes that never shipped.** `origin/maintenance/fork-corrections-20261129`
    holds 8 commits that are not on `live` (`git cherry` marks all 8 `+`), 11 days old.
    They include an image fix, a tool-schema fix, a terminal-notification fix and
    "correct PATCH.md ledger entries and record superseded claims". So the ledger on
    `live` contains entries already known to be wrong.
12. **The prompt-cache fix is not running.** Fork PRs #4, #5 and #6 were reviewed as
    "merge" on 12-10 and are still open. #2 was to be closed and is still open.
13. **An intent map.** 22 of the 46 commits on `live` carry no `HERMES-FORK` id. They
    hold 1,236 runtime lines, a quarter of the fork. The ledger cannot tell you which
    intent they belong to.
14. **Upstream progress.** "Offered" has been the status for 52 days.

### What should be good but is bad

15. **PR #141732** (see item 3). A merge from upstream went wrong and nobody noticed.
16. **The tests.** 7,838 lines, 264 tests, 700 uses of mocks and fakes (2.7 per test).
    Intent 017 alone has 2,000 test lines for 971 runtime lines. Tests outnumber code
    1.6 to 1 and the updater still failed on first contact with the real machine. They
    prove the fakes work.
17. **The typing.** In 4,819 added runtime lines: 102 `getattr(` calls, 76
    `isinstance(`, 20 `bool = True/False` parameters, 32 broad `except`, 5
    `health: allow` waivers, and **0** `Enum` or `Literal`. A mode is a string read
    through `getattr(ctx, "progress_compositor_mode", "off")` so that fake contexts in
    tests keep working (`PATCH.md:335-337`). The repo rule says input is parsed into "a
    frozen dataclass, `Enum`, `Literal`"; BeautifulRust says make invalid states
    unrepresentable and use no `bool` parameters. The fork does the opposite.
18. **The Discord queue design.** 18 commits in three days (11-20 to 11-22), including
    one "Revert the fixed-window Discord queue stack" and one "Restore fixed Discord
    batches", then "Harden", "Release dropped", "Release unadmitted", "Release
    bypassed". The design was found by patching. The end state is now known and has
    never been written once, cleanly.

### Blind spots we never talked about

19. **`state.db` is 2.5 GB** (223,382 messages since 2026-08-26). You said never delete
    sessions; nothing says how big this may grow or how it is backed up.
20. **You are one user.** "It's just me in the server." Cross-user refusal, capability
    budgets, multi-profile scoping and "a human rename made during title generation"
    guards defend against people who do not exist.
21. **Working files are part of the mess.** 27 worktrees (9.7 GB), 91 local and 58
    remote branches, 33,347 files (800 MB) in `.scratchpad/`, 264 MB in
    `upstream-planning/`, 3.6 GB in `Documents/Codex/2026-10-17`: about 14.4 GB.
    Agents copy whatever they find.
22. **Config options with one user and one value.** `progress_compositor:
    single_message`, `rename_manual_threads: true`, `auto_thread_archive_duration:
    10080`, `busy_text_debounce_seconds: 30`. Each option is a second code path kept
    alive for nobody.

## Five options, from safe to wild

23. **A. Re-port everything.** Carry all 20 intents onto v1.0.0 as before. Known cost: 33
    conflicts now, and again at every release.
24. **B. Cull, then re-port.** Delete what the evidence says is unused, re-port the rest
    as core patches. Smaller, same structure, same problem next release.
25. **C. Stock first.** Run unpatched v1.0.0 for a week. Write down what actually hurts.
    Add back only that. The burden of proof moves to keeping.
26. **D. Edge-only fork.** Everything Discord lives inside `plugins/platforms/discord/`
    and uses the published hooks (v1.0.0 has `pre_gateway_dispatch`,
    `post_gateway_admission`, `transform_llm_output`). Generic bug fixes go upstream as
    small issues with a repro. Nothing of yours in `gateway/`. (Item 79: not achievable;
    about 15 `gateway/` files still need edits.)
27. **E. Own the front end.** A small personal Discord bot drives stock Hermes through
    its API. Zero fork forever, but you rebuild threads, attachments and slash commands
    that Hermes already has.

**My pick: C, then D, written fresh.** Software is free to write, so do not carry
November's patch stack forward. Run stock v1.0.0, then rebuild the three things you
love (instant Working message, queue numbers, titles) once, inside the Discord plugin,
around one typed `Batch` object with an explicit state enum. The updater, the ledger and
the ceremony then have nothing left to protect and can be deleted. B is the fallback if
a hook turns out to be missing.

## Simplification plan

| # | Thing | Before | Target |
|---|---|---|---|
| 28 | Runtime lines carried | 4,872 | ≤ 1,500 |
| 29 | Runtime files touched | 104 (37 in `gateway/`) | ≤ 15 (0 in `gateway/`); see item 79, about 15 in `gateway/` |
| 30 | Intents | 20 | about 9 |
| 31 | Private updater | 1,109 lines | 0 (stock `hermes update`) |
| 32 | `PATCH.md` + archive | 1,223 lines | 0 (`git log upstream/main..live` is the ledger) |
| 33 | Fork skills | 118 lines + 7 reference files | one skill, about 25 lines |
| 34 | Test lines | 7,838 | ≤ 2,500, behaviour only |
| 35 | Remote branches / worktrees | 58 / 27 | ≤ 8 / ≤ 3 |
| 36 | `.scratchpad` in the repo | 800 MB, 33,347 files | 0 |
| 37 | Upstream PRs | 5 open, 1 broken, 34 unsent branches | 4 small ones, rest deleted |

Targets 28, 29 and 34 are **GUESSED** (about 60%): they assume option D's hooks are
enough. The "before" column is **PROVEN**.

Verdict per intent (runtime lines in brackets):

| # | Intent | Verdict | Why |
|---|---|---|---|
| 38 | 021 session messages (290) | Delete | 0 calls in 136,681 |
| 39 | 007 quota durations (19) | Delete | its consumer does not read it |
| 40 | 001, 016, 028 updater (1,109) | Delete | only needed by a core fork |
| 41 | 023 Windows update drain (67) | Re-check on v1.0.0, likely delete with 40 | |
| 42 | 017, 018 Working message and queue (1,445 + most of the 1,236 unlabelled) | Rewrite once in the plugin | you use and like it |
| 43 | 012 titles and `/rename` (714) | Rewrite smaller | used (82 `/rename` log hits), but 714 lines for a rename is the single-user guards |
| 44 | 005 response footer (120) | Keep if you still read it, else delete | question 59 |
| 45 | 002 drafts (20), 013 seven-day threads (21), 004 thread cooldown (65), 003 command sync (6) | Keep, all in the plugin already | small |
| 46 | 015, 027, 029, 030, 031, 032 generic fixes (about 510 + 032) | Upstream as issues with a repro; carry until fixed | not personal |

## Checks I ran

47. **PROVEN.** The installed checkout equals `origin/live`: both at `bb71139bfd`
    (`git log -1` in `%LOCALAPPDATA%/hermes/hermes-agent`). **Not checked:** which
    commit the running gateway process actually loaded.
48. **PROVEN.** Fork size: 185 files, +14,172/−831; runtime 104 files +4,872, tests 71
    files +7,838, docs 10 files +1,462 (`git diff --numstat ae2a81ccc0 origin/live`).
49. **PROVEN.** `live` does not merge onto `upstream/main`: 33 conflicts
    (`git merge-tree --write-tree`).
50. **PROVEN.** `send_session_message` has 0 of 136,681 tool calls in `state.db`,
    2026-08-26 to 2026-12-10, read-only. The detector works: `terminal` shows 26,335.
51. **PROVEN.** Upstream PRs: 5 open, 0 maintainer reviews, 0 merged by you in 30 days;
    4,654 merged overall; 34,517 open (`gh pr view`, GitHub search counts).
52. **PROVEN.** 8 commits on `maintenance/fork-corrections-20261129` are not
    patch-equivalent to anything on `live`. **GUESSED (70%)** that they were not redone
    some other way.
53. **PROVEN.** Upstream concepts: `progress_compositor`, `absorbed_message_ids`,
    `update_pin_stage`, `transform_gateway_response` and `_preserve_root_union_properties`
    appear in 0 files on `upstream/main` (`git grep`). So none of the big intents was
    absorbed upstream.
54. **GUESSED (60%).** The Windows process-tree bug (032) is still upstream: no job-object
    reference in `terminal_backends/local.py` on `upstream/main`, but 9 other upstream
    files mention `CreateJobObject`.

## Questions, in one batch

55. Stock v1.0.0 for a week (option C) before anything is rebuilt: yes or no?
56. Delete the private updater and go back to stock `hermes update`, accepting a plain
    restart when you update?
57. Delete `PATCH.md` and the manual-override gate, and let commits plus tests be the
    record?
58. Upstream: keep the 4 healthy PRs and stop there, or stop offering altogether?
59. Do you still read the response footer (005)?
60. Ship the 8 stranded fixes and merge #4, #5, #6 now, or let the v1.0.0 move absorb
    them?
61. May I delete the 34 unsent offer branches, the stale worktrees and `.scratchpad`
    after showing you the list?

## Upstream issues noticed in passing

62. Windows foreground terminal commands may still leak process trees (see 54).
63. Root-union MCP tool fields are still dropped from model schemas (your #141723).
64. Windows search glob escapes are still translated as paths (your #141719).
65. The reconnect scan could dispatch a queued message twice (`PATCH.md:399-400` calls
    it "an inherited upstream gap"). Not re-checked on v1.0.0.

## What I did not check

- I ran no tests. Whether the fork's suite is green today is unknown.
- I read Claude transcripts only: not Codex sessions, not T3 threads. Prompts over 700
  characters were read truncated to 500.
- I measured the diff and read the whole ledger; I did not read all 4,872 runtime lines.
- I did not verify, intent by intent, what v1.0.0 now does natively. Item 53 is a
  symbol search, not a behaviour test.
- Option D's feasibility rests on the hook list alone. Whether a plugin can post the
  Working message before core admission is untested.
- Why upstream ignores the 5 PRs is unknown. The throughput query that would show who
  gets merged failed with a GitHub 502.

## Second opinion: where Astra 6 agrees, adds and disagrees

Astra's items are cited as A-numbers from
[its report](FORK-AUDIT-2026-12-10-astra.md).

### New findings from Astra

66. **The runaway-process fix (032) does not contain Git Bash children. PROVEN twice.**
    `tools/environments/local.py:1255` creates the job with `allow_breakaway=True`.
    Astra ran the exact `live` module (A10, A33). I then reproduced it separately with
    the same job flags and a `sleep | sleep` pipeline under Git Bash:

    | Job flags | Children in the job | Survived closing the job |
    |---|---|---|
    | kill-on-close + breakaway allowed (what `live` does) | 0 of 2 | 2 of 2 |
    | kill-on-close only | 2 of 2 | 0 of 2 |

    The ledger says children leave only if they "ask" to. The effect is proven; the
    cause is **GUESSED (80%)**: Git Bash's runtime asks for every child whenever the job
    permits it, so nothing stays in. A timed-out command
    can still leave its whole tree running, which is the 12-06 incident (3,273
    `bash.exe`, 53 GB) that 032 was written to end. The likely fix is one word,
    `allow_breakaway=False`, plus a test that starts a real pipeline. **Not checked:**
    whether anything relies on breakaway (a command that deliberately relaunches the
    gateway), and whether `server &` still survives a normal exit without it.
67. **A tool schema can keep a reference to data the sanitizer deleted. PROVEN by Astra
    (A13, A34), not re-run by me.** Fixed on the maintenance branch, broken on `live`.
    This is one of the 8 stranded fixes in item 11.
68. **One fork behaviour did reach upstream, through someone else.**
    [#157564](https://github.com/NousResearch/hermes-agent/pull/157564) by
    `kshitijk4poor`, merged 2026-11-19, sets Discord slash-command install types from
    the app's settings. **GUESSED (70%)** that it makes intent 003 unnecessary on
    v1.0.0. Item 3's "0 merges" is true of your own PRs only.
69. **Against the v1.0.0 tag the merge has 30 conflicts** (A32); my 33 is against
    `upstream/main`.
70. **No end-to-end acceptance test for the real workflow** (A8): image or text in →
    acknowledgement → correct log write → confirmation → still works after compaction
    and restart. I agree this is the first thing to build. It is the proof that makes
    option C safe.
71. **The cache fix measures bookkeeping, not billing** (A16). Nobody has shown that
    provider cache hits went up.

### Where we agree

72. Both pick the same direction: prove what stock v1.0.0 already does, then carry the
    smallest overlay. Both name the updater, the ledger, the branch sprawl, the stranded
    fixes and the untyped Discord state.

### Where we disagree

73. **One Working message across the whole queue.** Astra would question the requirement
    and try a receipt plus one progress message per turn (A5, A38). I would keep the
    requirement, because you asked for it in detail on 11-21 and 11-22 and said you
    "really like how this looks", and rewrite it. Your call: question 77.
74. **How much ledger and how many worktrees.** Astra: about 150 lines and 7 worktrees.
    Me: 0 lines and at most 3. Small difference; Astra's is the safer first step.
75. **An option I did not list** (A22): a dedicated health-logging path outside Hermes.
    It could make much of the fork irrelevant, at the cost of splitting the one health
    conversation you asked for on 11-21.

### Two more questions

76. Fix item 66 on `live` now (one-word change plus a real-pipeline test), ahead of
    everything else?
77. Working message: keep one message across the whole queue, or accept one per turn?

## Corrections after the build started (2026-12-11)

78. **The fork's Working message is not instant for photos. PROVEN** by the end-to-end
    test in [PR #14](https://github.com/ElliotDrel/hermes-agent/pull/14): on a photo,
    both stock v1.0.0 (👀 at 18.3 ms) and the fork (⏳ at 10.3 ms) acknowledge only after
    the attachment download starts (7.2 and 7.7 ms). Item 46's "the instant Working
    message" is true for text only. The Discord overlay rebuild has to close this.
79. **"0 files in `gateway/`" (items 26, 29) was wrong. PROVEN** by the v1.0.0 design
    study: a plugin has no message-received hook and no access to admission order, so
    the Working message and queue need edits to about 15 `gateway/` files, kept behind
    one small typed interface. The rebuild is still a fork, just a much smaller one.
80. **The busy-queue contract in the first test brief was wrong.** It expected busy
    messages to get separate turns; Elliot asked for them to be batched into one turn
    (intent 018). Corrected in PR #14.
81. **Stock v1.0.0 already covers more than this audit assumed. PROVEN** by the design
    study: command sync (003) is fixed upstream; the response footer, queue timings and
    missed-message backfill are stock config. Four bugs remain on v1.0.0: 004, 023,
    029, 032.
