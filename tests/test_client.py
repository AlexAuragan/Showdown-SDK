import asyncio
from typing import cast

import pytest
from websockets.asyncio.client import ClientConnection

from showdown_sdk.classes.client import Client
from showdown_sdk.classes.combat_handler import BaseCombatHandler
from showdown_sdk.classes.combat_handler.utils import Action
from showdown_sdk.exceptions import CombatHandlerError
from showdown_sdk.models.sdk import BattleState


class FakeWebSocket:
    def __init__(self) -> None:
        self.sent: list[str] = []

    async def send(self, message: str) -> None:
        self.sent.append(message)


class StubCombatHandler:
    choices: list[Action]
    sync_calls: int

    def __init__(self, choices: list[Action]) -> None:
        self.choices = choices
        self.sync_calls = 0

    def select_top_actions(self, battle_state: BattleState) -> list[Action]:
        del battle_state
        self.sync_calls += 1
        return list(self.choices)

    @classmethod
    def select_team_order(cls) -> list[int]:
        return [1, 2, 3, 4, 5, 6]


class StubAsyncCombatHandler(StubCombatHandler):
    async_calls: int

    def __init__(self, choices: list[Action]) -> None:
        super().__init__(choices)
        self.async_calls = 0

    async def async_select_top_actions(
        self, battle_state: BattleState
    ) -> list[Action]:
        del battle_state
        self.async_calls += 1
        return list(self.choices)

    @staticmethod
    async def async_select_team_order() -> list[int]:
        return [1, 2, 3, 4, 5, 6]


def make_client(handler: BaseCombatHandler) -> tuple[Client, FakeWebSocket]:
    websocket = FakeWebSocket()
    client = Client("ws://unused", combat_handler=handler)
    client.websocket = cast(ClientConnection, websocket)  # pyright: ignore[reportInvalidCast]
    client.battle_manager.room_id = "battle-gen4ou-42"
    client.battle_manager.request_id = 7
    return client, websocket


def test_act_awaits_async_handler_and_sends_first_choice() -> None:
    handler = StubAsyncCombatHandler([("move", 2), ("switch", 3)])
    client, websocket = make_client(handler)

    asyncio.run(client.act())

    assert websocket.sent == ["battle-gen4ou-42|/choose move 2|7"]
    assert handler.async_calls == 1
    assert handler.sync_calls == 0
    assert client.battle_manager.pending_choices == [("switch", 3)]


def test_rejected_choice_uses_next_choice_without_calling_handler() -> None:
    handler = StubCombatHandler([("move", 1), ("switch", 2)])
    client, websocket = make_client(handler)
    asyncio.run(client.act())
    client.battle_manager.request_id = None

    asyncio.run(client._retry_rejected_choice())  # pyright: ignore[reportPrivateUsage]

    assert websocket.sent == [
        "battle-gen4ou-42|/choose move 1|7",
        "battle-gen4ou-42|/choose switch 2|7",
    ]
    assert handler.sync_calls == 1
    assert client.battle_manager.request_id is None


def test_act_rejects_an_empty_action_ranking() -> None:
    handler = StubCombatHandler([])
    client, websocket = make_client(handler)

    with pytest.raises(CombatHandlerError, match="no ranked actions"):
        asyncio.run(client.act())

    assert websocket.sent == []
