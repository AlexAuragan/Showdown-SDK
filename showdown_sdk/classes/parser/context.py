from collections.abc import Callable
from dataclasses import dataclass, field

from showdown_sdk.classes.parser.events.base import BaseEvent
from showdown_sdk.classes.parser.models import (
    EffectSource,
    PokemonIdent,
    ProtocolMessage,
)
from showdown_sdk.exceptions import ParserStateError
from showdown_sdk.models.pokemon import MajorStatus

## Data models


@dataclass
class ProtocolContext:
    gen: int | None = None
    active_ability_states: dict[tuple[str, str | None], set[str]] = field(
        default_factory=dict
    )

    known_ability_states: dict[tuple[str, str | None], set[str]] = field(
        default_factory=dict
    )
    baton_pass_pending: set[str] = field(default_factory=set)

    def snapshot(self) -> ProtocolContext:
        """Return an isolated copy for tentative in-group context updates."""
        return ProtocolContext(
            gen=self.gen,
            active_ability_states={
                key: set(abilities)
                for key, abilities in self.active_ability_states.items()
            },
            known_ability_states={
                key: set(abilities)
                for key, abilities in self.known_ability_states.items()
            },
            baton_pass_pending=set(self.baton_pass_pending),
        )


@dataclass(frozen=True)
class ParsedCondition:
    current_hp: int
    max_hp: int | None
    status: MajorStatus | None


@dataclass
class TargetModifiers:
    # Critical-hit metadata applies to the next damage line for this target.
    next_critical: bool = False
    # Effectiveness normally applies to each hit of the same move.
    effectiveness: float = 1.0


@dataclass
class EffectParseContext:
    player_id: str | None
    source: EffectSource
    protocol_context: ProtocolContext
    action_id: int | None = None
    modifiers: dict[PokemonIdent, TargetModifiers] = field(default_factory=dict)
    move_origin: EffectSource | None = (
        None  # Needed for mimic/mirrormove shenanigans
    )

    @property
    def gen(self) -> int:
        gen = self.protocol_context.gen
        if gen is None:
            raise ParserStateError(
                "gen was accessed before getting initilazed", state="gen"
            )
        return gen


@dataclass
class MoveParseState:
    success: bool = True
    does_hit: bool = True
    failure_reason: str | None = None
    hit_count: int | None = None


EffectHandler = Callable[[ProtocolMessage, EffectParseContext], list[BaseEvent]]
EffectPredicate = Callable[[ProtocolMessage, EffectParseContext], bool]


@dataclass(frozen=True)
class EffectRule:
    predicate: EffectPredicate
    handler: EffectHandler
