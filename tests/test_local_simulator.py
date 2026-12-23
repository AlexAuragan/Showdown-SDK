"""Live integration against the pinned Node engine (no Showdown server)."""

import asyncio
import shutil
from pathlib import Path
from typing import override

import pytest

from showdown_sdk.classes.combat_handler import (
    AsyncMaxBasePowerCombatHandler,
    MaxBasePowerCombatHandler,
)
from showdown_sdk.classes.combat_handler.utils import Action
from showdown_sdk.exceptions import BattleSyncError
from showdown_sdk.features.battle import BattleFeatures, battle_to_features
from showdown_sdk.features.oracle import oracle_battle_to_features
from showdown_sdk.local_simulator import LocalSimulator
from showdown_sdk.local_simulator.runner import NODE_DIRECTORY
from showdown_sdk.models.sdk import BattleState

pytestmark = pytest.mark.skipif(
    shutil.which("node") is None
    or not (NODE_DIRECTORY / "node_modules" / "pokemon-showdown").is_dir(),
    reason="Optional local simulator: install pinned dependencies with npm ci",
)


class RecordingPolicy(MaxBasePowerCombatHandler):
    def __init__(self, *, oracle: bool, invalid_first: bool = False) -> None:
        self.oracle: bool = oracle
        self.invalid_first: bool = invalid_first
        self.observations: list[BattleFeatures] = []

    @override
    def select_top_actions(self, battle_state: BattleState) -> list[Action]:
        public = battle_to_features(battle_state)
        self.observations.append(public)
        if self.oracle:
            privileged = oracle_battle_to_features(battle_state, public=public)
            assert privileged.available_actions == public.available_actions
            assert len(privileged.enemy_team) == 6
        else:
            assert battle_state.custom_showdown_battlestate is None
        actions = super().select_top_actions(battle_state)
        if self.invalid_first and len(self.observations) == 1:
            return [("move", 99), *actions]
        return actions


@pytest.mark.parametrize("oracle_sides", [(True, False), (False, True)])
def test_oracle_delivery_per_side(oracle_sides: tuple[bool, bool]):
    async def run():
        policies = [RecordingPolicy(oracle=enabled) for enabled in oracle_sides]
        async with LocalSimulator() as simulator:
            await simulator.run_battle(
                *policies, seed=42, request_state=oracle_sides
            )
        assert all(policy.observations for policy in policies)

    asyncio.run(run())


def test_local_oracle_public_parity_and_ranked_retry(
    monkeypatch: pytest.MonkeyPatch,
):
    monkeypatch.setenv("SHOWDOWN_VALIDATE_REQUEST_STATE", "1")
    monkeypatch.setenv("SHOWDOWN_RECORD_REQUEST_STATE", "1")

    async def run():
        public = RecordingPolicy(oracle=False)
        oracle = RecordingPolicy(oracle=True, invalid_first=True)
        async with LocalSimulator() as simulator:
            plain = await simulator.run_battle(
                public,
                MaxBasePowerCombatHandler(),
                seed=42,
                request_state=False,
            )
            privileged = await simulator.run_battle(
                oracle, MaxBasePowerCombatHandler(), seed=42, request_state=True
            )
        # Rejected first choice must consume a ranked fallback, not consult
        # the policy again. Oracle mode must not change public observations.
        assert public.observations == oracle.observations
        assert plain.p1.final_state == privileged.p1.final_state
        assert plain.p2.final_state == privileged.p2.final_state
        assert plain.p1.winner == privileged.p1.winner == privileged.p2.winner
        assert privileged.p1.move_count > 0
        assert privileged.p1_manager.last_battle_turn_states
        assert privileged.p2_manager.last_battle_turn_states
        assert plain.p1_manager.last_battle_turn_states == []
        assert any(obs.force_switch for obs in oracle.observations)

    asyncio.run(run())


def test_interleaved_async_handlers_and_reuse(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("SHOWDOWN_VALIDATE_REQUEST_STATE", "1")

    async def run():
        async with LocalSimulator(max_concurrency=3) as sim:

            async def battle(index: int):
                return await sim.run_battle(
                    AsyncMaxBasePowerCombatHandler(),
                    MaxBasePowerCombatHandler(),
                    seed=42,
                    index=index,
                    request_state=True,
                )

            results = await asyncio.gather(*(battle(i) for i in range(6)))
            assert len({r.p1.room_id for r in results}) == 6
            assert all(r.p1.winner == r.p2.winner for r in results)
            repeated = await battle(0)
            assert repeated.p1.final_state == results[0].p1.final_state
            assert repeated.p2.final_state == results[0].p2.final_state

    asyncio.run(run())


def test_decision_limit_and_worker_recovery():
    async def run():
        async with LocalSimulator() as sim:
            with pytest.raises(BattleSyncError, match="decision limit"):
                await sim.run_battle(
                    MaxBasePowerCombatHandler(),
                    MaxBasePowerCombatHandler(),
                    max_decisions=1,
                )
            result = await sim.run_battle(
                MaxBasePowerCombatHandler(), MaxBasePowerCombatHandler()
            )
            assert result.p1.move_count > 0

    asyncio.run(run())


def test_cancelled_battle_does_not_break_worker():
    async def run():
        entered = asyncio.Event()

        class BlockingPolicy(AsyncMaxBasePowerCombatHandler):
            @override
            async def async_select_top_actions(
                self, battle_state: BattleState
            ) -> list[Action]:
                entered.set()
                await asyncio.Future()
                raise AssertionError("unreachable")

        async with LocalSimulator() as sim:
            task = asyncio.create_task(
                sim.run_battle(BlockingPolicy(), MaxBasePowerCombatHandler())
            )
            await asyncio.wait_for(entered.wait(), 10)
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task
            result = await sim.run_battle(
                MaxBasePowerCombatHandler(), MaxBasePowerCombatHandler()
            )
            assert result.p1.move_count > 0

    asyncio.run(run())


def test_worker_filters_private_protocol():
    async def run():
        async with LocalSimulator() as sim:
            batch = await sim._batch(  # pyright: ignore[reportPrivateUsage]
                op="start",
                battle="privacy",
                seed=42,
                index=0,
                format="gen4randombattle",
                oracle=False,
            )
            import json

            for side, lines in batch["lines"].items():
                assert not any(line.startswith("|split|") for line in lines)
                requests = [
                    json.loads(line[9:])
                    for line in lines
                    if line.startswith("|request|")
                ]
                assert len(requests) == 1
                assert requests[0]["side"]["id"] == side
                switches = [
                    line for line in lines if line.startswith("|switch|")
                ]
                assert len(switches) == 2
                foe_switch = next(
                    line
                    for line in switches
                    if not line.startswith(f"|switch|{side}")
                )
                assert foe_switch.split("|")[-1] == "100/100"
            assert batch["oracle"] is None
            await sim._rpc(op="dispose", battle="privacy")  # pyright: ignore[reportPrivateUsage]

    asyncio.run(run())


def test_worker_command_error_is_explicit_and_isolated():
    async def run():
        async with LocalSimulator() as sim:
            with pytest.raises(RuntimeError, match="Invalid seed/index"):
                await sim.run_battle(
                    MaxBasePowerCombatHandler(),
                    MaxBasePowerCombatHandler(),
                    seed=10**30,
                )
            result = await sim.run_battle(
                MaxBasePowerCombatHandler(), MaxBasePowerCombatHandler()
            )
            assert result.p1.move_count > 0

    asyncio.run(run())


def test_gen1_to_gen4_singles_formats(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("SHOWDOWN_VALIDATE_REQUEST_STATE", "1")

    async def run():
        async with LocalSimulator() as sim:
            for gen in range(1, 5):
                for tier in (
                    "randombattle",
                    "ou",
                    "ubers@@@!standard,standardag",
                    "customgame",
                    "1v1",
                ):
                    fmt = f"gen{gen}{tier}"
                    info = await sim.describe_format(fmt)
                    assert info["gen"] == gen
                    if info["generated_team"]:
                        p1_team = p2_team = None
                    else:
                        p1_team = await sim.generate_team(fmt, seed=42, index=0)
                        p2_team = await sim.generate_team(fmt, seed=42, index=1)
                        assert p1_team == await sim.generate_team(
                            fmt, seed=42, index=0
                        )
                        await sim.validate_team(fmt, p1_team)
                    result = await sim.run_battle(
                        RecordingPolicy(oracle=True),
                        RecordingPolicy(oracle=True),
                        format=fmt,
                        p1_team=p1_team,
                        p2_team=p2_team,
                        seed=42,
                        request_state=True,
                        allow_unverified_tiers=tier == "1v1",
                    )
                    assert result.p1.winner == result.p2.winner
                    assert result.p1_manager.battle_state.gen == gen

    asyncio.run(run())


def test_teamset_validation_and_stadium_formats(
    monkeypatch: pytest.MonkeyPatch,
):
    from showdown_sdk import EVs
    from showdown_sdk.exceptions import (
        TeamRejectedError,
        UnsupportedProtocolError,
    )
    from showdown_sdk.models.sdk import PokemonSet, TeamSet

    monkeypatch.setenv("SHOWDOWN_VALIDATE_REQUEST_STATE", "1")

    async def run():
        async with LocalSimulator() as sim:
            for fmt in ("gen1stadiumou", "gen2stadiumou"):
                teams = [
                    await sim.generate_team(fmt, seed=42, index=i)
                    for i in range(2)
                ]
                result = await sim.run_battle(
                    RecordingPolicy(oracle=True),
                    RecordingPolicy(oracle=True),
                    format=fmt,
                    p1_team=teams[0],
                    p2_team=teams[1],
                    seed=42,
                    request_state=True,
                    allow_unverified_tiers=True,
                )
                assert result.p1.winner == result.p2.winner

            p1 = TeamSet(
                [
                    PokemonSet(
                        "Pichu",
                        moves=["Thunder Shock"],
                        level=5,
                        ability="Static",
                        evs=EVs(0, 0, 0, 0, 0, 1),
                    )
                ]
            )
            p2 = TeamSet(
                [
                    PokemonSet(
                        "Charmander",
                        moves=["Scratch"],
                        level=5,
                        ability="Blaze",
                        evs=EVs(0, 0, 0, 0, 0, 1),
                    )
                ]
            )
            await sim.validate_team("gen4lc", p1)
            with pytest.raises(TeamRejectedError):
                await sim.validate_team("gen4randombattle", p1)
            with pytest.raises(RuntimeError, match="singles format"):
                await sim.describe_format("gen4doublescustomgame")
            with pytest.raises(RuntimeError, match="singles format"):
                await sim.describe_format("gen5ou")
            with pytest.raises(RuntimeError, match="team rejected"):
                await sim.run_battle(
                    MaxBasePowerCombatHandler(),
                    MaxBasePowerCombatHandler(),
                    format="gen4ou",
                )
            with pytest.raises(
                UnsupportedProtocolError, match="Game tier not implemented"
            ):
                await sim.run_battle(
                    MaxBasePowerCombatHandler(),
                    MaxBasePowerCombatHandler(),
                    format="gen4lc",
                    p1_team=p1,
                    p2_team=p2,
                )
            result = await sim.run_battle(
                RecordingPolicy(oracle=True),
                RecordingPolicy(oracle=True),
                format="gen4lc",
                p1_team=p1,
                p2_team=p2,
                seed=42,
                request_state=True,
                allow_unverified_tiers=True,
            )
            assert result.p1_manager.battle_state.format.tier == "LC"

    asyncio.run(run())


def test_async_team_preview_and_picked_team_size(
    monkeypatch: pytest.MonkeyPatch,
):
    monkeypatch.setenv("SHOWDOWN_VALIDATE_REQUEST_STATE", "1")

    class PreviewPolicy(AsyncMaxBasePowerCombatHandler):
        @override
        @staticmethod
        async def async_select_team_order() -> list[int]:
            return [6, 5, 4, 3, 2, 1]

    async def run():
        fmt = "gen4ou@@@Team Preview,Picked Team Size = 3"
        async with LocalSimulator() as sim:
            teams = [
                await sim.generate_team(fmt, seed=42, index=i) for i in range(2)
            ]
            result = await sim.run_battle(
                PreviewPolicy(),
                MaxBasePowerCombatHandler(),
                format=fmt,
                p1_team=teams[0],
                p2_team=teams[1],
                seed=42,
                request_state=True,
            )
            assert len(result.p1_manager.battle_state.team) == 3
            assert len(result.p2_manager.battle_state.team) == 3

    asyncio.run(run())


def test_gen1_challenge_cup_dig_immune_target(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("SHOWDOWN_VALIDATE_REQUEST_STATE", "1")

    async def run():
        async with LocalSimulator() as sim:
            result = await sim.run_battle(
                MaxBasePowerCombatHandler(),
                MaxBasePowerCombatHandler(),
                format="gen1challengecup",
                seed=42,
                index=0,
                request_state=True,
                allow_unverified_tiers=True,
            )
            assert result.p1.winner == result.p2.winner
            assert result.p1.move_count > 6

    asyncio.run(run())


def test_fuzz_failure_artifacts_and_reproducibility(tmp_path: Path):
    import json
    from dataclasses import asdict

    from scripts.fuzz_local_simulator import Case, run_case

    async def run():
        case = Case("gen4ou", 42, 0, 0.1, 1)
        async with LocalSimulator() as sim:
            with pytest.raises(BattleSyncError, match="decision limit"):
                await run_case(sim, case, tmp_path)
            assert case.p1_team and case.p2_team
            with pytest.raises(BattleSyncError, match="decision limit"):
                await run_case(sim, Case(**asdict(case)), tmp_path)
        manifests = list(tmp_path.glob("*/case.json"))
        assert len(manifests) == 2
        assert json.loads(manifests[0].read_text()) == json.loads(
            manifests[1].read_text()
        )
        for manifest in manifests:
            for file in ("p1_raw.txt", "p2_raw.txt", "error.txt"):
                assert (manifest.parent / file).stat().st_size > 0

    asyncio.run(run())


def test_same_group_ability_start_and_end_after_transform() -> None:
    from showdown_sdk.classes.combat_handler.base_handler import (
        BaseCombatHandler,
    )
    from showdown_sdk.models.sdk import PokemonSet, TeamSet

    class Scripted(BaseCombatHandler):
        plan: list[str]
        turn: int

        def __init__(self, plan: list[str]) -> None:
            self.plan = plan
            self.turn = 0

        @override
        def select_top_actions(self, battle_state: BattleState) -> list[Action]:
            self.turn += 1
            want = self.plan[(self.turn - 1) % len(self.plan)]
            names = [move.name for move in battle_state.available_moves]
            index = names.index(want) if want in names else 0
            return [("move", index + 1)] + [
                ("move", slot + 1)
                for slot in range(len(names))
                if slot != index
            ]

        @override
        @classmethod
        def select_team_order(cls) -> list[int]:
            return [1]

    async def run():
        p1 = TeamSet(
            [
                PokemonSet(
                    "Ditto",
                    moves=["Growl", "Transform"],
                    level=1,
                    ability="Limber",
                )
            ]
        )
        p2 = TeamSet(
            [
                PokemonSet(
                    "Regigigas",
                    moves=["False Swipe", "Leech Seed"],
                    level=100,
                    ability="Slow Start",
                )
            ]
        )
        async with LocalSimulator() as sim:
            result = await sim.run_battle(
                Scripted(["Growl", "Transform"]),
                Scripted(["False Swipe", "Leech Seed"]),
                format="gen4customgame",
                p1_team=p1,
                p2_team=p2,
                seed=1,
                request_state=(False, False),
                allow_unverified_tiers=True,
            )
        assert result.p1.winner == result.p2.winner

    asyncio.run(run())
