# Discord food-log eval

Run from the repo root in the [test environment](../../CONTRIBUTING.md) with
`--extra discord --extra mcp` included when building it. Use trusted refs only.

## Production, no network

```powershell
python -m evals.food_log.history --profile "$HOME\Hermes-Workspace"
```

The source opens with `mode=ro`. Online backup copies 256 pages per step.
Only the temporary copy is queried. Ignored `results/` holds `scorecard.json`,
`summary.md` and sensitive `cases.json`. Never upload these files.
A turn is a distinct Discord user snowflake, excluding internal events and summaries.
Calls count unique assistant call IDs per session, expanding deferred MCP batches.
Repeated identical write arguments within a session flag attempts, including retries.
Food counts require a successful, non-replayed receipt. Compactions count distinct
user summary timestamps. Acknowledgements use matched gateway reaction receipts.
Usage adds auxiliary tasks to session counters once. USD prefers estimates.
Cache hit = read / (read + uncached input). Days use New York time. Multi-day
usage is prorated by turns. Calls before the first ID count on session start day.
Revision is a session field, not a commit. A missing estimate or ack is null.

Candidates overlap. Missing means an explicit log/add/record request without a
confirmed receipt. No reply means no stored final answer. Stall means ≥120 s to
the stored answer. Vision on a native image is suspect. Dates compare against
the lineage root. These are review leads, not evidence of Discord delivery or
changes to external accounts. Replayed rows and omitted IDs can skew attribution.

## Isolated replay

```powershell
python -m evals.food_log.live --offline --ref origin/v1/live
python -m evals.food_log.live --ref origin/live --ref origin/v1/live --repeat 3 --max-turns 36 --max-usd 5
```

Offline uses the E2E fake Discord wire and provider with a real archived gateway.
Live sends data to Discord and a paid model. Use a private guild, a dedicated text
channel and two test bots. Enable Message Content on both. Give both View Channel,
Send Messages and Read Message History, the driver Attach Files and Hermes Add
Reactions. Keep other bots and members out. Set these environment variables.

- `FOOD_CHANNEL_ID`, `FOOD_BOT_ID`, `FOOD_BOT_TOKEN`, `FOOD_DRIVER_TOKEN`
- `FOOD_API_BASE` (HTTPS base including /v1), `FOOD_API_KEY`, `FOOD_MODEL`
- `FOOD_CONTEXT` (provider's hard combined token limit), `FOOD_MAX_USD_PER_M`
  (highest USD per million tokens, including output and long context)

Use a vision Chat Completions model reporting total usage with no flat fees.
The loopback proxy reserves a full context at the ceiling rate before each call,
including retries and auxiliaries, then settles reported tokens at that rate.
Unknown usage aborts. Both caps span all refs and repeats. This bounds estimates,
not invoices. Each archive gets its own PM environment and each run a new home.
Only the local ledger advertises the four write schemas from the installed servers.
It validates arguments and records attempts, without simulating remote state.

The default case follows [the offline E2E sequence](https://github.com/ElliotDrel/hermes-agent/pull/14).
For history, save a reviewed JSON array of selected cases under `results/` and use
`--cases PATH --photos DIR`. Check private text, labels, dates and missing photos
before sending. For the default case, name your own photos `01.jpg` and `02.jpg`. [Scenario fields](scenario.py) include ordered steps with text,
photo filenames, expected tool names and argument subsets, queued sends and
optional compression or restart. Remove volatile arguments when grading intent.
Public-domain USDA photos [01](https://commons.wikimedia.org/wiki/File:Blueberries.jpg)
and [02](https://commons.wikimedia.org/wiki/File:Strawberries.jpg) are bundled.

## Climb

Read `results/comparison.json` for each run and median/p95 by ref and case.
The ref score is the worst failing run, or the median if all runs pass.
First require every case to pass all five checks (16 points each). Writes must
match one-to-one at each checkpoint, replies must arrive, inputs must persist,
the start date must match and requested compression must occur.
Only then optimize the remaining 20 points. Equal weights keep one cheap metric
from dominating. Each earns 4/(1+x), with x measured in seconds to first visible
ack (scaled by coverage), 10k uncached and output tokens, $0.10 metered cost
or one excess call per turn. Cache earns 4 × hit ratio. Keep correctness perfect.
