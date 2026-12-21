"""Live integration against the pinned Node engine (no Showdown server)."""

import asyncio
import shutil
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
