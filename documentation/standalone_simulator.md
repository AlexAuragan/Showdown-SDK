# Standalone simulator: feasibility and migration plan

## Goal and scope

Run training battles on the same machine as Showdown-SDK and AI-CIF without
starting a Pokémon Showdown server, and ultimately retire
`pokemon-showdown-unlocked`. Do not reimplement Pokémon mechanics. The official
`pokemon-showdown` Node package is responsible for battles, random-team
selection, and action validation; the Python SDK keeps its policy, event,
feature and partially observed state interfaces.

The existing WebSocket `Client` remains supported for play on a real Showdown
server. We are not introducing a remote headless server unless measurements
show a compelling need. The local backend is optional: normal Python SDK
installation and use must not require Node.

## Phase 1 — Standalone feasibility prototype

The isolated project in `showdown_sdk/local_simulator/node/` uses the official npm
package pinned to **0.11.11**, with a committed lockfile. The benchmark remains independent of the Python backend and makes no changes
to `Client` or the training pipeline.

It uses `BattleStream` directly and Showdown's own example `RandomPlayerAI`,
with independent deterministic seeds for the engine, team generators, and each
policy, derived from a global seed and battle index. It runs Gen 1–4 random
singles battles. Neither user accounts, rooms, server processes nor a network
connection are involved after dependency installation.

The `--oracle` benchmark option takes one compact JSON snapshot per decision
batch, using the existing request-state schema migrated from the unlocked
fork. It does not expose snapshots to the policies. A battle digest includes
teams, input choices and result; identical seeds must produce identical
results even when battle lanes are interleaved or oracle capture is enabled.
The snapshot's shape is covered by prototype tests, but parity with Python's
full oracle feature extraction is a separate gate below.

### Run the prototype

From the SDK repository root, with Node.js 22.18+ and npm installed:

```bash
npm --prefix showdown_sdk/local_simulator/node ci --omit=optional
npm --prefix showdown_sdk/local_simulator/node test
```

```bash
# Engine-only throughput, one battle at a time.
node showdown_sdk/local_simulator/node/benchmark.cjs --battles 1000 --concurrency 1 --seed 42

# Same seeds, many in-flight battles, privileged observations enabled.
node showdown_sdk/local_simulator/node/benchmark.cjs --battles 1000 --concurrency 32 --seed 42 --oracle

# Inspect supported options.
node showdown_sdk/local_simulator/node/benchmark.cjs --help
```

The output is JSON with engine/Node versions, format, seed, policy settings,
completed battles, turns, decisions, unavailable-choice retries, snapshot
bytes, wall-clock throughput, CPU time, peak **process** RSS and deterministic
battle digest. Concurrency is round-robin interleaving of in-flight battles
within one Node.js thread, not multicore parallelism. Errors stop the run and
include the battle index and seed; the decision cap is a hard failure, not a
fabricated tie.

This is an **engine-only** microbenchmark: its random agents run in Node and
it excludes Python parsing, tensors, model inference, cross-process IPC and
network traffic. Its battles/s cannot be treated as an end-to-end SDK speedup.
The upstream test agent uses its own policy (move probability 0.7), not the
SDK's random policy. Runtime timings include initial engine/Dex loading on
first use. Compare identical seeds and parameters with oracle off and on.

The prototype uses the pinned package's `BattleStream.pushMessage`, `battle`
property and example AI implementation, which are implementation-sensitive.
Keep the dependency pinned; re-run tests on any attempted upgrade. The package
version is not assumed to be the same simulator/data revision as the fork.

### Initial feasibility results

Development runs on Linux x86_64, Node 24.24.0, engine 0.11.11, with the
same 1,000 Gen 4 Random Battle seeds (global seed 42):

| | 1 lane, oracle off | 32 lanes, oracle on |
| --- | ---: | ---: |
| Completed | 1,000 | 1,000 |
| Wall time | 43.04 s | 55.88 s |
| Battles/s | 23.24 | 17.89 |
| Decisions/s | 2,388 | 1,839 |
| Peak process RSS | 487 MiB | 600 MiB |
| Oracle snapshots | 0 | 55,562 |

Both runs produced 102,791 decisions, 46,659 turns, 488 p1 wins, 502 p2 wins,
and 10 ties. Both had 94 unavailable-choice retries and 87 private updates.
Both returned the digest
`fa9238754047e000da72b7e90c88c34184ba7e2749c73b1d04721e2b07b0ac0c`.
The six Node tests passed, including a regression for the private Struggle
activation encountered in the first stress run. The two benchmark settings
have different concurrency and oracle settings, so their times do not isolate
the cost of oracle capture or predict real training throughput.

## Phase 2 — Prove SSDK compatibility before expanding scope

- Record the exact engine, SDK, environment and benchmark parameters. Run the
  existing Python tests unchanged and benchmark the current SDK over WebSocket.
- Build a small persistent Node worker and Python IPC adapter. Define a typed,
  versioned protocol for start, public/per-player updates, decision requests,
  canonical actions, oracle snapshot, errors and completion. Use a single
  process per Python worker with bounded concurrent battle lanes. No new
  network service or mandatory Node dependency.
- Preserve the exact existing event/reducer and handler contract. Deliver
  public updates to both players, split private updates correctly, apply
  updates before the associated decision, and explicitly support wait states,
  forced switches, choice rejection/retry and terminal outcomes. Do not send
  omniscient data to the actor. Do not reimplement legal-action or Pokémon
  mechanics inside the bridge.
- Verify exact snapshot fields against `check_battle_state_against_showdown`
  and `oracle_battle_to_features`; adapt the serializer narrowly if upstream
  data types differ. Compare public and oracle states, event histories, action
  masks, rewards and battle results using seeded transcripts, replay fixtures
  and differential tests. A successful Node microbenchmark does not establish
  any of this parity.
- Start with Gen 4 Random Battles (AI-CIF's main format). Only expand to other
  formats after resolving any discrepancies. Validate failures, cancellation,
  resource cleanup, process exit, reproducibility and hidden information.

### SDK integration

`showdown_sdk.local_simulator.LocalSimulator` is an optional async runner.
It starts a single Node subprocess on entering its context and disposes
each battle independently. Both sides use their own existing SDK Parser
and BattleManager. The worker uses upstream channel extraction for public
and private protocol messages, synthetic increasing request IDs, and the
existing oracle serializer. The Python side calls the existing sync or
async combat handlers, consumes ranked fallbacks for rejected choices,
and returns both existing `BattleResult` objects plus their managers
(including `last_battle_history` and `last_battle_turn_states`).

Protocol version 1 uses newline-delimited JSON over stdin/stdout:
`ping`, `format`, `validate_team`, `generate_team`, `start`, `choose`, and
`dispose`. Each command receives an
explicit success or error response. In-flight battles are interleaved,
not parallelized across Node cores. The context owns the subprocess;
await all battle calls before leaving it. A timeout or broken transport
terminates the worker rather than allowing subsequent battles to consume
a mismatched response. A policy error, rejected ranking, cancellation,
or decision limit disposes the affected battle. A separate simulator
instance can be used per training process.

The runner resolves **Gen 1–4 singles formats** from the pinned Showdown
engine, including custom rules, and retains the original SDK safety
whitelist: Random Battle, OU, Ubers and Custom Game. Generated-team formats use the engine's
own generator. For other formats, pass both `p1_team` and `p2_team` as
SDK `TeamSet` objects or packed Showdown strings. Teams are validated
and normalized by upstream `TeamValidator` before the battle starts.
`LocalSimulator.validate_team(format, team)` can also be called directly,
including as the validator for the existing `SampleTeamGenerator`.
Team preview uses the existing sync/async combat-handler team-order
methods. Other engine-valid singles tiers require an explicit
`allow_unverified_tiers=True` argument to `run_battle` for experimental
testing. They are not certified as supported by the SDK. No other parser,
feature or oracle validation is disabled by this opt-in.

The engine remains responsible for all battle rules. The runner does not
emulate login, rooms, server commands or matchmaking. Its synthetic room
IDs are only SDK bookkeeping. The original WebSocket transport remains
available; the shared parser/reducer keeps the supported-tier whitelist
and converts exact public HP reports (e.g. Stadium OU) to percentages.
Debug formats use normal percentage-based observations by default.

This is format-general transport support, not a guarantee of correct SDK
features in every niche format. The existing SDK assumes at most six
Pokémon per side for feature extraction. Gen 1 Hackmons Cup randomizes
base stats and emits novel stat announcements not yet represented by the
SDK. A strict oracle comparison exposed a Gen 1 Challenge Cup Dig status
mismatch with seed 42, index 0 and MaxBasePower handlers; the reducer now
clears the semi-invulnerable phase when the second charge turn executes.
Other failures remain explicit; the fuzz tool exists to find and reproduce
them.

By default, the runner honors `SHOWDOWN_USE_REQUEST_STATE`; override with
`request_state=True/False` on each battle, or a `(p1, p2)` boolean tuple to enable oracle delivery to only one side. With oracle enabled,
`SHOWDOWN_VALIDATE_REQUEST_STATE=1` runs the existing strict validator,
and `SHOWDOWN_RECORD_REQUEST_STATE=1` retains first decision snapshots
per turn. As with the WebSocket client, the privileged snapshot is present
on the state object for the critic; actor policies must use
`battle_to_features`, not the privileged oracle feature extractor.

Example concurrent use:

```python
async with LocalSimulator(max_concurrency=32) as simulator:
    results = await asyncio.gather(
        *(
            simulator.run_battle(
                MaxBasePowerCombatHandler(),
                MaxBasePowerCombatHandler(),
                seed=42,
                index=i,
                request_state=True,
            )
            for i in range(32)
        )
    )
```

The Python wheel includes the Node scripts and lockfile, not node_modules.
After Python installation, find and install the optional dependency:

```bash
NODE_DIR="$(python -c 'from showdown_sdk.local_simulator.runner import NODE_DIRECTORY; print(NODE_DIRECTORY)')"
npm --prefix "$NODE_DIR" ci --omit=optional
```

If the installed package directory is read-only, copy the Node directory
to a writable location, install there and pass `node_directory=Path(...)`
to the constructor. Python-only users do not need Node. The SDK's
regression tests skip local integration tests when the optional dependency
is missing; CI installs it and runs both suites.

The initial integration was validated on Python 3.14 and Node 24:
120 seeded complete Gen 4 battles with deterministic MaxBasePower policies,
strict oracle validation, and oracle feature extraction at every decision.
Integration tests exercise public-observation parity with and without
oracle, ranked retry, forced switch, privacy filtering, concurrent
battles, async handlers, cancellation and continued worker use. This
does not yet establish server-vs-local differential parity or verify
AI-CIF's training loop. Those remain separate migration gates.

### Fuzz the local SDK

```bash
# Default: 100 seeded battles per format, Gen 1–4
# Random Battle, OU, custom-rules Ubers and Custom Game.
uv run scripts/fuzz_local_simulator.py

# Select formats and concurrency; run longer campaigns.
uv run scripts/fuzz_local_simulator.py --format gen2ou --format gen4ou --battles 1000 --concurrency 16 --seed 42

# Reproduce exactly one failed case.
uv run scripts/fuzz_local_simulator.py --replay logs/local_fuzz/<failure>/case.json
```

The script explicitly opts into experimental tiers to exercise the SDK.
It uses independent seeded random combat handlers per side,
strict per-decision oracle validation, and both public and privileged
feature extraction. It stops on the first failure, cancels and cleans up
sibling battles, and exits nonzero. The failure folder contains both
player raw transcripts, the exception traceback and the exact seed,
index, policy settings and packed teams in `case.json`. These transcripts
include privileged snapshots for debugging and must not be used as
public observations.

For non-random formats the default team builder generates candidate
teams from the appropriate generation's official random-team generator
and submits them to the target format's validator, with bounded retries.
This is deliberately not a universal team generator: restrictive formats
may require different sets or team sizes (e.g. Little Cup). Pass
`--team1` and `--team2` with Showdown text exports for these formats.
Invalid or exhausted team generation is an explicit failure, not a
silently skipped test. Exact packed teams are retained for replays.

The expanded integration tests cover all four generations, random and
supplied teams, custom rules and asynchronous team preview with picked
team size. Experimental tests exercise 1v1, Little Cup, Stadium OU and
Challenge Cup without adding them to the supported tiers. The fuzz campaign
completed 160 battles across the 16 default format/generation combinations.

## Phase 3 — Measure end-to-end, then choose the architecture

Compare on the user's actual training hardware:

1. Existing WebSocket backend to the external simulation machine (baseline).
2. Existing WebSocket backend with server on the training machine (control).
3. Local backend with the same Python policies, feature/tensorization code,
   oracle configuration, format, concurrency, teams/seeds where controllable,
   and simulator revision as the control wherever possible.

After warmup, repeat each workload and compare battles/s, decisions/s, CPU and
RAM, GPU utilization, IPC/network wait, and failure rates. Separate simulator
cost from overall rollout and training wall time. Benchmark 1, 4, 8, 16, 32,
64 lanes and larger counts only if resource limits permit. Do not equate 1,000
simultaneous battles with 1,000 battles per second.

Proceed if local simulation is robust and faster or makes infrastructure
meaningfully simpler without competing excessively with training. Keep the
remote WebSocket backend if it performs better with the actual workload. A
remote *headless* transport is an optional later extension, not part of this
branch's initial target.

## Phase 4 — Migrate AI-CIF and retire the fork

After compatibility and performance gates pass, introduce a configurable local
runner for data generation, oracle-critic warmup, population self-play and
evaluation. Preserve the existing GPU inference broker, dataset/checkpoint
schemas, choice and outcome contracts, and reproducibility conventions. Test
the entire Training V2 smoke pipeline with the local backend and compare its
outputs with existing compatible runs. AI-CIF currently consumes SDK through
Forgejo; synchronize and pin the tested revision before switching.

The unlocked repository can be archived only after its consumers have migrated
and all required privileged features and regression checks work with upstream
Showdown. Standard server play continues through `Client`; a remote run that
still needs the old `/requeststate` endpoint must retain the fork until then.
