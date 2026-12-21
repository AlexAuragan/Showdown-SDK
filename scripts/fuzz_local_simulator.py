"""Fuzz the SDK against the local Showdown engine, without a server.

    uv run scripts/fuzz_local_simulator.py
    uv run scripts/fuzz_local_simulator.py --format gen2ou --battles 1000
    uv run scripts/fuzz_local_simulator.py --replay logs/local_fuzz/.../case.json

Every battle has deterministic independent engine, team and policy seeds.
A failure saves both private protocol transcripts, the exact packed teams
(if supplied/generated), the seed/index, the policy settings and traceback.
The process exits nonzero on any failure. No successful logs are written.
"""

import argparse
import asyncio
import json
import os
import traceback
from dataclasses import asdict, dataclass
from datetime import UTC, datetime
from pathlib import Path
from time import perf_counter
from typing import cast, override

from showdown_sdk.classes.combat_handler import RandomMoveCombatHandler
from showdown_sdk.classes.combat_handler.utils import Action
from showdown_sdk.features.battle import battle_to_features
from showdown_sdk.features.oracle import oracle_battle_to_features
from showdown_sdk.local_simulator import LocalSimulator
from showdown_sdk.models.sdk import BattleState, TeamSet

FORMATS = [
    f"gen{gen}{tier}"
    for gen in range(1, 5)
    for tier in (
        "randombattle",
        "ou",
        "ubers@@@!standard,standardag",
        "customgame",
    )
]
BATTLES_PER_FORMAT = 100
CONCURRENCY = 8
SEED = 42
SWITCH_CHANCE = 0.1
MAX_DECISIONS = 10000
OUTPUT = Path("logs/local_fuzz")


@dataclass
class Case:
    format: str
    seed: int
    index: int
    switch_chance: float
    max_decisions: int
    p1_team: str | None = None
    p2_team: str | None = None


class FuzzPolicy(RandomMoveCombatHandler):
    @override
    def select_top_actions(self, battle_state: BattleState) -> list[Action]:
        public = battle_to_features(battle_state)
        oracle_battle_to_features(battle_state, public=public)
        return super().select_top_actions(battle_state)


class Transcript:
    def __init__(self) -> None:
        self.lines: dict[str, list[str]] = {"p1": [], "p2": []}
        self.rooms: dict[str, str] = {}

    def record(self, side: str, batch: list[str]) -> None:
        if batch[0].startswith(">"):
            self.rooms[side] = batch[0]
        else:
            self.lines[side].append(self.rooms[side])
        self.lines[side].extend(batch)

    def save(self, directory: Path) -> None:
        for side, lines in self.lines.items():
            (directory / f"{side}_raw.txt").write_text(
                "".join(f"{i} 0 {line}\n" for i, line in enumerate(lines, 1)),
                encoding="utf-8",
            )


async def run_case(sim: LocalSimulator, case: Case, output: Path) -> None:
    trace = Transcript()
    try:
        info = await sim.describe_format(case.format)
        if not info["generated_team"]:
            # Two independent deterministic candidate streams. Validation is
            # handled by Showdown, never by a Python approximation of rules.
            if case.p1_team is None:
                case.p1_team = await sim.generate_team(
                    case.format, seed=case.seed, index=2 * case.index
                )
            if case.p2_team is None:
                case.p2_team = await sim.generate_team(
                    case.format, seed=case.seed, index=2 * case.index + 1
                )
        await sim.run_battle(
            FuzzPolicy(case.switch_chance, seed=f"{case.seed}:{case.index}:p1"),
            FuzzPolicy(case.switch_chance, seed=f"{case.seed}:{case.index}:p2"),
            format=case.format,
            seed=case.seed,
            index=case.index,
            p1_team=case.p1_team,
            p2_team=case.p2_team,
            request_state=True,
            allow_unverified_tiers=True,
            max_decisions=case.max_decisions,
            protocol_trace=trace.record,
        )
    except Exception:
        stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%S%f")
        directory = output / f"{stamp}-{case.seed}-{case.index}"
        directory.mkdir(parents=True)
        (directory / "case.json").write_text(
            json.dumps(asdict(case), indent=2) + "\n", encoding="utf-8"
        )
        (directory / "error.txt").write_text(
            traceback.format_exc(), encoding="utf-8"
        )
        trace.save(directory)
        print(
            f"FAILED {case.format} seed={case.seed} index={case.index}: {directory}",
            flush=True,
        )
        raise


def _team(path: Path | None) -> str | None:
    if path is None:
        return None
    return TeamSet.from_showdown(path.read_text(encoding="utf-8")).to_packed()


async def run(args: argparse.Namespace) -> None:
    os.environ["SHOWDOWN_VALIDATE_REQUEST_STATE"] = "1"
    output = Path(cast(str, args.output))
    concurrency = cast(int, args.concurrency)
    async with LocalSimulator(max_concurrency=concurrency) as sim:
        if args.replay is not None:
            data = cast(
                dict[str, object],
                json.loads(Path(cast(str, args.replay)).read_text()),
            )
            case = Case(
                format=cast(str, data["format"]),
                seed=cast(int, data["seed"]),
                index=cast(int, data["index"]),
                switch_chance=cast(float, data["switch_chance"]),
                max_decisions=cast(int, data["max_decisions"]),
                p1_team=cast(str | None, data["p1_team"]),
                p2_team=cast(str | None, data["p2_team"]),
            )
            await run_case(sim, case, output)
            print(f"PASS {case.format} seed={case.seed} index={case.index}")
            return

        formats = cast(list[str], args.format or FORMATS)
        battles = cast(int, args.battles)
        start_index = cast(int, args.index)
        seed = cast(int, args.seed)
        teams = (
            _team(cast(Path | None, args.team1)),
            _team(cast(Path | None, args.team2)),
        )
        for fmt in formats:
            start = perf_counter()
            # Bounded batches avoid creating thousands of waiting tasks.
            # TaskGroup cancels siblings on the first failure and waits
            # for their disposal before exiting the simulator context.
            for offset in range(0, battles, concurrency):
                async with asyncio.TaskGroup() as group:
                    for idx in range(
                        start_index + offset,
                        start_index + min(offset + concurrency, battles),
                    ):
                        group.create_task(
                            run_case(
                                sim,
                                Case(
                                    fmt,
                                    seed,
                                    idx,
                                    cast(float, args.switch_chance),
                                    cast(int, args.max_decisions),
                                    *teams,
                                ),
                                output,
                            )
                        )
            print(
                f"PASS {fmt}: {battles} battles in {perf_counter() - start:.2f}s",
                flush=True,
            )


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--format", action="append", help="Repeat to select multiple formats"
    )
    parser.add_argument("--battles", type=int, default=BATTLES_PER_FORMAT)
    parser.add_argument("--concurrency", type=int, default=CONCURRENCY)
    parser.add_argument("--seed", type=int, default=SEED)
    parser.add_argument(
        "--index", type=int, default=0, help="First battle index"
    )
    parser.add_argument("--switch-chance", type=float, default=SWITCH_CHANCE)
    parser.add_argument("--max-decisions", type=int, default=MAX_DECISIONS)
    parser.add_argument(
        "--team1", type=Path, help="Optional Showdown export text"
    )
    parser.add_argument(
        "--team2", type=Path, help="Optional Showdown export text"
    )
    parser.add_argument("--output", default=str(OUTPUT))
    parser.add_argument("--replay", help="Repeat a saved case.json exactly")
    args = parser.parse_args()
    if (
        args.battles <= 0
        or args.concurrency <= 0
        or args.index < 0
        or args.max_decisions <= 0
        or not 0 <= args.switch_chance <= 1
    ):
        parser.error(
            "Counts must be positive, index nonnegative and switch-chance between 0 and 1"
        )
    asyncio.run(run(args))


if __name__ == "__main__":
    main()
