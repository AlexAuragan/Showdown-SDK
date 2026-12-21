# Showdown SDK

An SDK for building [Pokémon Showdown](https://pokemonshowdown.com/) bots in
Python. `Showdown SDK` connects to a Showdown server over the websocket
protocol the server speaks, drives one or more battles, and exposes the
in-battle state that the protocol reveals so you can plug in your own decision
logic. The library handles the plumbing: connection, login, room tracking,
protocol parsing, action timeouts, and a structured battle-state model.

## Scope
As I currently am the only one working on this project, I limited the scope to
gens up to 4. I am not against implementing futur gens after, but each generation
comes with new mecanics and make the code more complicated and, more importantly,
hard to test.

## Why not poke-env
If you don't know about [poke-env](https://github.com/hsahovic/poke-env), it does what this SDK does but better.

I tried to train AIs with poke-env at first, but I quickly was overwhelmed because it wasn't very intuitive to me, and I found some data I wanted to be missing. I didn't know what quirks were decisions from poke-env, lack of knowledge from me of poke-env or even contraints caused by Pokémon / Pokémon-showdown.<br>
I knew I needed to rebuild this library myself to understand better how pokemon is working, and to have an interface that was more intuitive to what I wanted to build.

Overall, poke-env is older, more robust and better quality than my project, but if you feel like poke-env format is not right for you, you might want to have a quick look at what I am building here. And if, like me, you want to build your own SDK, don't hesitate to contact me to share questions.

### Things Showdown-SDK do better than poke-env
according to what I understand from poke-env
* Have an event centric model, i.e., the battle state is not what's central for the model but the events that transform it
* Have an easily accessible Dex object that surface all the pokemon/move/ability/item data
* A Feature extractor and helpers to turn a battle state and event into ML ready objects.

There is a lot poke-env do that Showdown-SDK do not though, like integration with specific ML libraries or better lobby management.

## Setting up a Showdown server

To use the SDK you need a Pokémon Showdown server to connect to. For
development, I recommend running a local server. It allows you to run as many
battles as you need without depending on the official server or disturbing real
players.

The official server setup instructions are available here:
[Setting up your own Pokémon Showdown server](https://github.com/smogon/pokemon-showdown/blob/master/server/README.md).

The scripts currently expect a server at:

```text
ws://127.0.0.1:8000/showdown/websocket
```

If your server uses a different address, change `WEBSOCKET_URL` near the top of
`scripts/generate_battles.py`.

## Getting more data with my Showdown fork

The standard Showdown protocol contains everything needed to play a battle, but
it does not expose the complete internal state of the simulator. For training
and testing, I wanted to compare what the SDK understood with what was actually
happening inside Showdown.

I therefore forked Pokémon Showdown into
[pokemon-showdown-unlocked](https://github.com/AlexAuragan/pokemon-showdown-unlocked)
and added a `/requeststate` endpoint. When enabled, the SDK can ask for a
snapshot of the simulator's internal state at each decision point.

This has three main uses:

* Differential testing: compare our reconstructed `BattleState` with the real
  Showdown state and catch discrepancies that would otherwise be invisible.
* Better regression fixtures: record both the raw protocol and the real states,
  which makes crashes and desyncs much easier to reproduce and understand.
* Privileged training features: during training, access information that would
  normally be hidden from the player, such as the opponent's complete team.

This is optional. Normal SDK usage works against a standard Showdown server.
The custom endpoint is meant for a server you control, not for getting an unfair
advantage on the public ladder.

The behaviour is controlled by three environment variables:

* `SHOWDOWN_USE_REQUEST_STATE=1`: ask the fork for the internal state.
* `SHOWDOWN_VALIDATE_REQUEST_STATE=1`: compare the internal state with the SDK
  state and raise on discrepancies.
* `SHOWDOWN_RECORD_REQUEST_STATE=1`: retain the synchronized states for
  debugging, replays, or training data.

To use these features, run the fork using the same setup process as an official
Showdown server.

## Testing
I cannot promise the code is free of bug, the ones I spent most time and energy
hunting for are BattleState discrepency with the actual battle state.
Thankfully, pokemon showdown code is easy enough to edit to surface a command
to access its internal battle state. While it would obviously be cheating, it
was a great tool to make sure our interpretation of what's happening in combat
is in sync with the real thing.

At some point, I implemented differencial testing, i.e. each battle that caused
a crash or desync with showdown was recorded in tests/sample_battles and they
now all pass. (We all wish I did that from the start but oh well).

Right now, the SDK can run over tenth of thousands of battle without a single
crash or desync, that's the best I can promise you.

## Usage

If your goal (like me) is to implement an AI that plays Pokémon, the best place
to start is `scripts/generate_battles.py`. The configuration is near the top of
the file: you can select formats, the number of battles, the number of clients,
and what gets recorded.

Install the dependencies and run the tests first:

```bash
uv sync --dev
uv run pytest tests
```

With your local Showdown server running, you can then generate battles with:

```bash
uv run scripts/generate_battles.py
```

To build your own bot, implement `BaseCombatHandler` and replace the combat
handler used by the script with your implementation. Feature extraction and
vectorization functions are in `showdown_sdk/features/` and
`showdown_sdk/vectorizer/`.

All the Dex data is available in `showdown_sdk/dex_data` in JSON format. If you
need to regenerate it, use:

```bash
uv run scripts/download_dex.py
```

More details about the internal design are available in
[`documentation/architecture.md`](documentation/architecture.md) and
[`documentation/lifetime.md`](documentation/lifetime.md).

## Experimental standalone simulator

Run Gen 1–4 supported singles battles locally using the same Python combat handlers and
battle state, without a WebSocket server or the unlocked fork. Install Node.js
22.18+ and the pinned upstream engine once:

```bash
npm --prefix showdown_sdk/local_simulator/node ci --omit=optional
```

```python
import asyncio
from showdown_sdk.classes.combat_handler import RandomMoveCombatHandler
from showdown_sdk.local_simulator import LocalSimulator


async def main():
    async with LocalSimulator() as simulator:
        result = await simulator.run_battle(
            RandomMoveCombatHandler(),
            RandomMoveCombatHandler(),
            seed=42,
            index=0,
            request_state=True,  # optional privileged critic snapshot
        )
        print(result.p1.winner, result.p1.move_count)


asyncio.run(main())
```

For formats that require teams, pass `format="gen4ou"` and
`p1_team=...`, `p2_team=...` (SDK `TeamSet` objects or packed teams).
The upstream engine validates the format and the supplied teams, including
custom rules. The original SDK tier whitelist (Random Battle, OU, Ubers
and Custom Game) remains enforced. Other engine-valid singles tiers are
experimental and require explicit opt-in via `allow_unverified_tiers=True`.
The SDK's existing singles mechanics/feature limitations still apply.

Fuzz the local parser, reducers, oracle and feature extraction with seeded
battles (no server):

```bash
uv run scripts/fuzz_local_simulator.py --format gen4ou --battles 1000
```

Failures save both player transcripts and a reproducible case manifest.
One persistent Node process handles multiple concurrent battles. The existing
WebSocket `Client` remains available. For installed wheels, the Node files are
bundled but npm dependencies must be installed separately (see the
[standalone simulator documentation](documentation/standalone_simulator.md)).
