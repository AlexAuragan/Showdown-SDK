import asyncio
from random import Random, random, shuffle
from typing import override

from showdown_sdk.classes.combat_handler.base_handler import (
    AsyncBaseCombatHandler,
    BaseCombatHandler,
)
from showdown_sdk.classes.combat_handler.utils import Action
from showdown_sdk.exceptions import CombatHandlerError
from showdown_sdk.models.sdk import BattleState

## Public class


class RandomMoveCombatHandler(BaseCombatHandler):
    """A stateless AI policy: it never owns battle state, it only decides."""

    def __init__(
        self, switch_chance: float = 0.1, *, seed: int | str | None = None
    ) -> None:
        self.switch_chance: float = switch_chance
        self._random: Random | None = Random(seed) if seed is not None else None

    @override
    def select_top_actions(self, battle_state: BattleState) -> list[Action]:
        team = battle_state.team
        switch_candidates = [
            pkmn
            for pkmn in team
            if pkmn.curr_hp > 0 and (pkmn.id != battle_state.curr_pokemon)
        ]
        if battle_state.force_switch and not switch_candidates:
            raise CombatHandlerError(
                f"No switch targets available in team: {team!r}"
            )

        # Use the party slot directly (1-indexed), matched by object identity
        # so stale or duplicate ids can't shift the index.
        switches = [
            (
                "switch",
                next(i for i, p in enumerate(team, start=1) if p is chosen),
            )
            for chosen in switch_candidates
        ]
        shuffle_choices = (
            self._random.shuffle if self._random is not None else shuffle
        )
        shuffle_choices(switches)

        if battle_state.force_switch:
            return switches

        moves = battle_state.available_moves
        usable = [move for move in moves if not move.disabled]
        if not usable:
            raise CombatHandlerError(f"No usable moves available: {moves!r}")
        move_actions = [
            (
                "move",
                next(i for i, m in enumerate(moves, start=1) if m is chosen),
            )
            for chosen in usable
        ]
        shuffle_choices(move_actions)

        random_value = (
            self._random.random() if self._random is not None else random()
        )
        if random_value <= self.switch_chance and switches:
            return switches + move_actions
        return move_actions + switches

    @override
    @classmethod
    def select_team_order(cls) -> list[int]:
        return [1, 2, 3, 4, 5, 6]


class AsyncRandomMoveCombatHandler(
    RandomMoveCombatHandler, AsyncBaseCombatHandler
):
    """Async variant of :class:`RandomMoveCombatHandler`.

    Reuses the synchronous decision logic but exposes the async combat
    handler interface, running the work off the event loop.
    """

    @override
    async def async_select_top_actions(
        self, battle_state: BattleState
    ) -> list[Action]:
        return await asyncio.to_thread(self.select_top_actions, battle_state)

    @override
    @staticmethod
    async def async_select_team_order() -> list[int]:
        return [1, 2, 3, 4, 5, 6]
