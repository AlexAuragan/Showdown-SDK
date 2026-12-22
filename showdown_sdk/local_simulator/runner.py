"""Run SDK combat handlers against the pinned upstream Node simulator."""

import asyncio
import json
import re
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from time import perf_counter
from typing import Self, TypedDict, cast, final
from uuid import uuid4

from showdown_sdk import LogManager
from showdown_sdk.classes.battle_manager import (
    BattleManager,
    apply_battle_event,
)
from showdown_sdk.classes.client.client import (
    record_request_state,
    use_request_state,
    validate_request_state,
)
from showdown_sdk.classes.combat_handler.base_handler import (
    AsyncBaseCombatHandler,
    BaseCombatHandler,
)
from showdown_sdk.classes.dt import BattleResult
from showdown_sdk.classes.parser.events import BattleEvent, DiscardedEvent
from showdown_sdk.classes.parser.events.battle import DecisionRequestEvent
from showdown_sdk.classes.parser.parser import Parser
from showdown_sdk.exceptions import (
    BattleSyncError,
    CombatHandlerError,
    InvalidActionError,
    TeamRejectedError,
    UnhandledEventError,
)
from showdown_sdk.models.sdk import TeamSet, check_battle_state_against_showdown


class _Response(TypedDict):
    ok: bool
    result: object
    error: str


class _End(TypedDict):
    winner: str | None
    turns: int
    engine_turns: int
    seed: str | None
    p1team: str | None
    p2team: str | None


class LocalFormat(TypedDict):
    gen: int
    generated_team: bool


class _Batch(TypedDict):
    lines: dict[str, list[str]]
    end: _End | None
    oracle: str | None


ProtocolTrace = Callable[[str, list[str]], None]


NODE_DIRECTORY = Path(__file__).with_name("node")


def _packed_team(team: TeamSet | str | None) -> str:
    if team is None:
        return ""
    packed = team.to_packed() if isinstance(team, TeamSet) else team
    if not packed:
        raise ValueError("An explicit team cannot be empty")
    return packed


@dataclass
class LocalBattleResult:
    p1: BattleResult
    p2: BattleResult
    p1_manager: BattleManager
    p2_manager: BattleManager


def _battle_context(
    end: _End | None,
    *,
    room: str,
    format: str,
    seed: int,
    index: int,
) -> str:
    parts = [
        f"room={room!r}",
        f"format={format!r}",
        f"seed={seed}",
        f"index={index}",
    ]
    if end is not None:
        parts.extend(
            [
                f"engine_seed={end['seed']!r}",
                f"engine_turns={end['engine_turns']!r}",
                f"p1_team={end['p1team']!r}",
                f"p2_team={end['p2team']!r}",
            ]
        )
    return " ".join(parts)


@final
class _Player:
    def __init__(
        self,
        side: str,
        handler: BaseCombatHandler,
        room: str,
        logger: LogManager,
        trace: ProtocolTrace | None,
        allow_unverified_tiers: bool,
    ) -> None:
        self.side = side
        self.trace = trace
        self.preview_submitted = False
        self.handler = handler
        self.manager = BattleManager(side, logger)
        self.manager.battle_state.allow_unverified_tiers = (
            allow_unverified_tiers
        )
        self.parser = Parser(self.manager)
        self.parser.expecting_battle_room = True
        self.manager.battle_finished = (
            asyncio.get_running_loop().create_future()
        )
        self.manager.battle_started_at = perf_counter()
        self.feed([f">{room}", "|init|battle"])

    def feed(self, lines: list[str], *, record: bool = True) -> None:
        if record and lines and self.trace is not None:
            self.trace(self.side, lines)
        for line in lines:
            try:
                events = self.parser.handle_line(line)
            except InvalidActionError:
                if self.preview_submitted:
                    raise
                self.manager.choice_rejected = True
                continue
            for event in events:
                if isinstance(event, BattleEvent):
                    if isinstance(event, DecisionRequestEvent):
                        self.preview_submitted = False
                    apply_battle_event(self.manager, event)
                elif not isinstance(event, DiscardedEvent):
                    raise UnhandledEventError(
                        f"Unexpected local event: {event!r}"
                    )

    async def choice(self) -> str | None:
        manager = self.manager
        if manager.requires_team_preview:
            handler = self.handler
            if isinstance(handler, AsyncBaseCombatHandler):
                order = await handler.async_select_team_order()
            else:
                order = handler.select_team_order()
            manager.requires_team_preview = False
            self.preview_submitted = True
            return "team " + ",".join(str(slot) for slot in order)
        if manager.request_id is not None:
            handler = self.handler
            if isinstance(handler, AsyncBaseCombatHandler):
                choices = await handler.async_select_top_actions(
                    manager.battle_state
                )
            else:
                choices = handler.select_top_actions(manager.battle_state)
            manager.pending_choices = list(choices)
            manager.pending_choices_rqid = manager.request_id
            manager.last_request_id = manager.request_id
        elif not manager.choice_rejected:
            return None
        elif manager.pending_choices_rqid != manager.last_request_id:
            raise BattleSyncError(
                "Local choice retry belongs to another request"
            )
        else:
            manager.retry_count += 1
        if not manager.pending_choices:
            raise CombatHandlerError(
                f"{self.side}: no ranked actions remain on turn {manager.turn}"
            )
        action, index = manager.pending_choices.pop(0)
        manager.request_id = None
        manager.choice_rejected = False
        return f"{action} {index}"


@final
class LocalSimulator:
    """One persistent Node process, shared by concurrent async battle calls.

    Install the Node dependencies once with npm ci in NODE_DIRECTORY.
    Each call has independent parsers, managers and seed/index; callers
    retain responsibility for any randomness within their Python policies.
    """

    def __init__(
        self,
        *,
        node: str = "node",
        timeout: float = 30,
        max_concurrency: int = 32,
        node_directory: Path = NODE_DIRECTORY,
    ) -> None:
        if timeout <= 0 or max_concurrency <= 0:
            raise ValueError("timeout and max_concurrency must be positive")
        self.node = node
        self.node_directory = node_directory
        self.timeout = timeout
        self._process: asyncio.subprocess.Process | None = None
        self._lock = asyncio.Lock()
        self._slots = asyncio.Semaphore(max_concurrency)
        self._logger: LogManager | None = None

    async def __aenter__(self) -> Self:
        if self._process is not None:
            raise RuntimeError("LocalSimulator is already started")
        if not (
            self.node_directory / "node_modules" / "pokemon-showdown"
        ).is_dir():
            raise RuntimeError(
                f"Install the local simulator with npm --prefix {self.node_directory} ci --omit=optional"
            )
        self._process = await asyncio.create_subprocess_exec(
            self.node,
            str(self.node_directory / "worker.cjs"),
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            limit=4 * 1024 * 1024,
        )
        try:
            await self._rpc(op="ping")
        except BaseException:
            await self.close()
            raise
        return self

    async def __aexit__(self, *_: object) -> None:
        await self.close()

    async def close(self) -> None:
        async with self._lock:
            process, self._process = self._process, None
            if process is not None:
                if process.stdin is not None:
                    process.stdin.close()
                try:
                    await asyncio.wait_for(process.wait(), self.timeout)
                except TimeoutError:
                    process.kill()
                    await process.wait()
                    raise

    async def _rpc(self, **message: str | int | bool) -> object:
        async with self._lock:
            process = self._process
            if process is None or process.returncode is not None:
                raise RuntimeError("Local simulator process is not running")
            stdin, stdout = process.stdin, process.stdout
            assert stdin is not None and stdout is not None

            async def exchange() -> _Response:
                stdin.write(
                    (json.dumps({"version": 1, **message}) + "\n").encode()
                )
                await stdin.drain()
                raw = await stdout.readline()
                if not raw:
                    raise RuntimeError("Local simulator closed its stdout")
                return cast(_Response, json.loads(raw))

            # Cancellation must not leave an unread response for a different
            # battle. Finish the exchange before releasing the process lock.
            task = asyncio.create_task(
                asyncio.wait_for(exchange(), self.timeout)
            )
            try:
                try:
                    response = await asyncio.shield(task)
                except asyncio.CancelledError:
                    await task
                    raise
            except Exception:
                if process.returncode is None:
                    process.kill()
                await process.wait()
                raise
            if not response["ok"]:
                raise RuntimeError(response["error"])
            return response["result"]

    async def _batch(self, **message: str | int | bool) -> _Batch:
        return cast(_Batch, await self._rpc(**message))

    async def describe_format(self, format: str) -> LocalFormat:
        """Resolve an engine format; this does not certify SDK tier support."""
        return cast(LocalFormat, await self._rpc(op="format", format=format))

    async def validate_team(self, format: str, team: TeamSet | str) -> None:
        """Validate a team with the upstream engine, like Client.validate_team."""
        result = cast(
            dict[str, list[str]],
            await self._rpc(
                op="validate_team",
                format=format,
                team=team.to_packed() if isinstance(team, TeamSet) else team,
            ),
        )
        if result["reasons"]:
            raise TeamRejectedError(result["reasons"])

    async def generate_team(
        self, format: str, *, seed: int = 0, index: int = 0, attempts: int = 100
    ) -> str:
        """Try seeded upstream random-team candidates against a custom format.

        This is a convenience for offline fuzzing, not a universal team builder.
        Returns a packed team; raises if no legal candidate is found.
        """
        result = cast(
            dict[str, str],
            await self._rpc(
                op="generate_team",
                format=format,
                seed=seed,
                index=index,
                attempts=attempts,
            ),
        )
        return result["team"]

    async def run_battle(
        self,
        p1: BaseCombatHandler,
        p2: BaseCombatHandler,
        *,
        seed: int = 0,
        index: int = 0,
        format: str = "gen4randombattle",
        p1_team: TeamSet | str | None = None,
        p2_team: TeamSet | str | None = None,
        request_state: bool | tuple[bool, bool] | None = None,
        allow_unverified_tiers: bool = False,
        protocol_trace: ProtocolTrace | None = None,
        log_manager: LogManager | None = None,
        max_decisions: int = 10000,
    ) -> LocalBattleResult:
        """Run one battle, returning both perspectives and their histories.

        The normal SDK tier whitelist applies. Experimental testing can opt
        into other engine-valid tiers without disabling parser/oracle checks.
        A (p1, p2) request_state tuple enables oracle delivery per side.
        """
        if max_decisions <= 0:
            raise ValueError("max_decisions must be positive")
        oracle = use_request_state() if request_state is None else request_state
        oracle_sides = oracle if isinstance(oracle, tuple) else (oracle, oracle)
        if len(oracle_sides) != 2 or not all(
            isinstance(enabled, bool)
            for enabled in cast(tuple[object, ...], oracle_sides)
        ):
            raise ValueError("request_state must be a bool or pair of bools")
        async with self._slots:
            format_id = re.sub(
                r"[^a-z0-9]", "", format.split("@@@", 1)[0].lower()
            )
            room = f"battle-{format_id}-{uuid4().hex}"
            if log_manager is None:
                if self._logger is None:
                    self._logger = LogManager()
                logger = self._logger
            else:
                logger = log_manager
            players = [
                _Player(
                    "p1",
                    p1,
                    room,
                    logger,
                    protocol_trace,
                    allow_unverified_tiers,
                ),
                _Player(
                    "p2",
                    p2,
                    room,
                    logger,
                    protocol_trace,
                    allow_unverified_tiers,
                ),
            ]
            try:
                batch = await self._batch(
                    op="start",
                    battle=room,
                    seed=seed,
                    index=index,
                    format=format,
                    p1_team=_packed_team(p1_team),
                    p2_team=_packed_team(p2_team),
                    oracle=any(oracle_sides),
                )
                decisions = 0
                while True:
                    snapshot = batch["oracle"]
                    end = batch["end"]
                    # Preserve both incoming perspectives even if the first
                    # parser raises on this batch.
                    if protocol_trace is not None:
                        for player in players:
                            lines = batch["lines"][player.side]
                            if lines:
                                protocol_trace(player.side, lines)
                    for player, receive_oracle in zip(
                        players, oracle_sides, strict=True
                    ):
                        player.feed(batch["lines"][player.side], record=False)
                        manager = player.manager
                        if (
                            receive_oracle
                            and manager.request_id is not None
                            and snapshot is not None
                        ):
                            player.feed(["|battlestate|" + snapshot])
                            if validate_request_state():
                                check_battle_state_against_showdown(
                                    manager.battle_state
                                )
                            if record_request_state():
                                manager.record_turn_start_state(
                                    manager.request_id
                                )
                    if end is not None:
                        results: list[BattleResult] = []
                        context = _battle_context(
                            end,
                            room=room,
                            format=format,
                            seed=seed,
                            index=index,
                        )
                        for player in players:
                            if player.parser.finish(player.side):
                                raise BattleSyncError(
                                    "Unexpected events after battle end: "
                                    + context
                                )
                            future = player.manager.battle_finished
                            if future is None or not future.done():
                                raise BattleSyncError(
                                    "Engine ended without SDK battle result: "
                                    + context
                                )
                            result = future.result()
                            if (
                                result.winner != end["winner"]
                                or result.move_count != end["turns"]
                            ):
                                raise BattleSyncError(
                                    "SDK result differs from simulator: "
                                    f"sdk_winner={result.winner!r} "
                                    f"sim_winner={end['winner']!r} "
                                    f"sdk_turns={result.move_count} "
                                    f"sim_turns={end['turns']} "
                                    + context
                                )
                            results.append(result)
                        return LocalBattleResult(
                            results[0],
                            results[1],
                            players[0].manager,
                            players[1].manager,
                        )

                    # A submitted choice usually yields an empty batch until
                    # the other side acts; leave its request pending.
                    for player in players:
                        choice = await player.choice()
                        if choice is not None:
                            break
                    else:
                        raise BattleSyncError(
                            "Simulator did not request another choice"
                        )
                    decisions += 1
                    if decisions > max_decisions:
                        raise BattleSyncError(
                            "Local battle exceeded decision limit"
                        )
                    batch = await self._batch(
                        op="choose",
                        battle=room,
                        side=player.side,
                        choice=choice,
                    )
            finally:
                for player in players:
                    future = player.manager.battle_finished
                    if future is not None and not future.done():
                        future.cancel()
                try:
                    if (
                        self._process is not None
                        and self._process.returncode is None
                    ):
                        await self._rpc(op="dispose", battle=room)
                finally:
                    logger.close_room(room)
