import json
import unicodedata
from collections.abc import Iterator, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import ClassVar, Self, override

from showdown_sdk.exceptions import DexDataError, ParserStateError
from showdown_sdk.utils import (
    Serializable,
    SerializableObject,
    expect_bool,
    expect_object,
)

## Constants


_DATASETS = frozenset(
    {
        "moves",
        "abilities",
        "items",
        "species",
        "types",
        "natures",
        "conditions",
        "learnsets",
    }
)


## Helpers


def to_id(value: str) -> str:
    """Normalize a human-readable Pokémon/Showdown name to a lookup ID."""
    normalized = unicodedata.normalize("NFKD", value).lower()
    return "".join(
        character
        for character in normalized
        if character.isascii() and character.isalnum()
    )


## Data models


@dataclass(slots=True)
class DexTable(Mapping[str, Serializable]):
    """Lazy mapping over one generated JSON dataset."""

    path: Path
    _data: dict[str, Serializable] | None = field(
        default=None, init=False, repr=False
    )

    def _load(self) -> dict[str, Serializable]:
        if self._data is None:
            if not self.path.is_file():
                raise DexDataError(
                    f"Dex data file does not exist: {self.path}. "
                    + "Run `uv run scripts/download_dex.py` first.",
                    path=self.path,
                )

            with self.path.open("r", encoding="utf-8") as file:
                data = expect_object(json.load(file), name=str(self.path))

            self._data = data

        return self._data

    @override
    def __getitem__(self, key: str) -> Serializable:
        data = self._load()

        if key in data:
            return data[key]

        normalized = to_id(key)
        if normalized in data:
            return data[normalized]

        raise DexDataError(
            f"Dex key {key!r} not found in {self.path.name}",
            key=key,
            path=self.path,
        )

    @override
    def __iter__(self) -> Iterator[str]:
        return iter(self._load())

    @override
    def __len__(self) -> int:
        return len(self._load())

    @override
    def __contains__(self, key: object) -> bool:
        if not isinstance(key, str):
            return False

        data = self._load()
        return key in data or to_id(key) in data

    def refresh(self) -> None:
        """Forget the in-memory copy so the next access rereads the JSON file."""
        self._data = None


@dataclass(slots=True)
class GenerationDex:
    """Lazy access to all datasets for one Pokémon generation."""

    number: int
    root: Path
    _tables: dict[str, DexTable] = field(
        default_factory=dict, init=False, repr=False
    )
    _metadata: SerializableObject | None = field(
        default=None, init=False, repr=False
    )
    _charge_moves: frozenset[str] | None = field(
        default=None, init=False, repr=False
    )
    _forme_base_map: dict[str, str] | None = field(
        default=None, init=False, repr=False
    )

    def __post_init__(self) -> None:
        if self.number < 1:
            raise DexDataError(
                f"Generation must be positive, got {self.number}"
            )

        directory = self.directory
        if not directory.is_dir():
            raise DexDataError(
                f"Generation {self.number} has not been downloaded: {directory}. "
                + "Run `uv run scripts/download_dex.py "
                + f"--gens {self.number}` first.",
                path=directory,
            )

    @property
    def directory(self) -> Path:
        return self.root / f"gen{self.number}"

    def table(self, name: str) -> DexTable:
        if name not in _DATASETS:
            valid = ", ".join(sorted(_DATASETS))
            raise DexDataError(
                f"Unknown Dex dataset {name!r}. Expected one of: {valid}",
                key=name,
            )

        table = self._tables.get(name)
        if table is None:
            table = DexTable(self.directory / f"{name}.json")
            self._tables[name] = table
        return table

    @property
    def moves(self) -> DexTable:
        return self.table("moves")

    @property
    def abilities(self) -> DexTable:
        return self.table("abilities")

    @property
    def items(self) -> DexTable:
        return self.table("items")

    @property
    def species(self) -> DexTable:
        return self.table("species")

    @property
    def types(self) -> DexTable:
        return self.table("types")

    @property
    def natures(self) -> DexTable:
        return self.table("natures")

    @property
    def conditions(self) -> DexTable:
        return self.table("conditions")

    @property
    def learnsets(self) -> DexTable:
        return self.table("learnsets")

    @property
    def metadata(self) -> SerializableObject:
        if self._metadata is None:
            path = self.directory / "metadata.json"
            with path.open("r", encoding="utf-8") as file:
                data = expect_object(json.load(file))
            self._metadata = data
        return self._metadata

    def move(self, name: str) -> Serializable:
        return self.moves[name]

    def ability(self, name: str) -> Serializable:
        return self.abilities[name]

    def item(self, name: str) -> Serializable:
        return self.items[name]

    def pokemon(self, name: str) -> Serializable:
        try:
            return self.species[name]
        except DexDataError:
            if not name or len(name) < 2:
                raise
            # Look up the base species via the forme-to-base map first.
            base = self.forme_base_map.get(name)
            if base is not None:
                return self.species[base]
            # Some forme letters (like Unown-A) are the default form
            # and not listed in cosmeticFormes.  Try stripping trailing
            # characters one at a time as a last resort.
            for i in range(len(name) - 1, 1, -1):
                prefix = name[:i]
                try:
                    return self.species[prefix]
                except DexDataError:
                    continue
            raise

    @property
    def forme_base_map(self) -> dict[str, str]:
        if self._forme_base_map is None:
            mapping: dict[str, str] = {}
            for species_id, raw_entry in self.species.items():
                entry = expect_object(raw_entry, name=f"species {species_id!r}")
                for field in ("otherFormes", "cosmeticFormes"):
                    formes = entry.get(field)
                    if isinstance(formes, list):
                        for forme_name in formes:
                            if not isinstance(forme_name, str):
                                raise DexDataError("Forme name is not a str")
                            mapping[to_id(forme_name)] = species_id
            self._forme_base_map = mapping
        return self._forme_base_map

    def learnset(self, name: str) -> Serializable:
        return self.learnsets[name]

    def get_charge_moves(self) -> frozenset[str]:
        if self._charge_moves is None:
            charge_moves: set[str] = set()

            for move_id, raw_move in self.moves.items():
                move = expect_object(raw_move, name=f"move {move_id!r}")

                raw_flags = move.get("flags")
                if raw_flags is None:
                    continue

                flags = expect_object(raw_flags, name=f"move {move_id!r}.flags")

                if flags.get("charge") == 1:
                    charge_moves.add(move_id)

            self._charge_moves = frozenset(charge_moves)

        return self._charge_moves

    def move_volatile_status(self, name: str) -> str | None:
        move_id = to_id(name)

        move = expect_object(self.move(move_id), name=f"move {move_id!r}")

        raw_volatile_status = move.get("volatileStatus")
        if raw_volatile_status is None:
            return None

        if not isinstance(raw_volatile_status, str):
            raise DexDataError(
                f"Expected move {move_id!r}.volatileStatus to be a string, "
                + f"got {type(raw_volatile_status).__name__}",
                key=move_id,
            )

        return raw_volatile_status

    def condition_duration(self, name: str) -> int | None:
        condition_id = to_id(name)
        condition = self.condition(condition_id)

        raw_duration = condition.get("duration")
        if raw_duration is None:
            return None

        if not isinstance(raw_duration, int):
            raise DexDataError(
                f"Expected condition {condition_id!r}.duration to be an int, "
                + f"got {type(raw_duration).__name__}",
                key=condition_id,
            )

        return raw_duration

    def is_charge_move(self, name: str) -> bool:
        return to_id(name) in self.get_charge_moves()

    def refresh(self) -> None:
        for table in self._tables.values():
            table.refresh()
        self._metadata = None
        self._charge_moves = None
        self._forme_base_map = None

    def condition(self, name: str) -> SerializableObject:
        condition_id = to_id(name)

        if condition_id in self.conditions:
            return expect_object(
                self.conditions[condition_id],
                name=f"condition {condition_id!r}",
            )

        for effect_type, table in (
            ("move", self.moves),
            ("ability", self.abilities),
            ("item", self.items),
        ):
            if condition_id not in table:
                continue

            effect = expect_object(
                table[condition_id], name=f"{effect_type} {condition_id!r}"
            )

            raw_condition = effect.get("condition")
            if raw_condition is None:
                continue

            return expect_object(
                raw_condition, name=f"{effect_type} {condition_id!r}.condition"
            )

        raise DexDataError(
            f"No condition {condition_id!r} in generation {self.number}",
            key=condition_id,
        )

    def is_volatile_copyable(self, name: str) -> bool:
        condition = self.condition(name)

        raw_no_copy = condition.get("noCopy")
        if raw_no_copy is None:
            return True

        return not expect_bool(
            raw_no_copy, name=f"condition {to_id(name)!r}.noCopy"
        )

    def is_contact_move(self, name: str) -> bool:
        move_id = to_id(name)
        move = expect_object(self.move(move_id), name=f"move {move_id!r}")

        raw_flags = move.get("flags")
        if raw_flags is None:
            return False

        flags = expect_object(raw_flags, name=f"move {move_id!r}.flags")
        return flags.get("contact") == 1


## Public API


@dataclass(slots=True, init=False)
class Dex:
    """Singleton entry point for generation-aware Pokémon Showdown data."""

    root: Path
    _generations: dict[int, GenerationDex]
    _metadata: SerializableObject | None

    _instance: ClassVar[Self | None] = None
    _initialized: ClassVar[bool] = False

    def __new__(cls) -> Self:
        if cls._instance is None:
            cls._instance = object.__new__(cls)
        return cls._instance

    def __init__(self) -> None:
        cls = type(self)
        if cls._initialized:
            return

        self.root = Path(__file__).resolve().parents[1] / "dex_data"
        self._generations = {}
        self._metadata = None
        cls._initialized = True

    @property
    def available_generations(self) -> tuple[int, ...]:
        generations: list[int] = []
        for path in self.root.glob("gen*"):
            if not path.is_dir():
                continue

            suffix = path.name[3:]
            if suffix.isdigit():
                generations.append(int(suffix))

        return tuple(sorted(generations))

    @property
    def latest_generation(self) -> int:
        generations = self.available_generations
        if not generations:
            raise DexDataError(
                f"No generated Dex data found under {self.root}. "
                + "Run `uv run scripts/download_dex.py` first.",
                path=self.root,
            )
        return generations[-1]

    @property
    def latest(self) -> GenerationDex:
        return self.gen(self.latest_generation)

    @property
    def metadata(self) -> SerializableObject:
        if self._metadata is None:
            path = self.root / "metadata.json"
            if not path.is_file():
                raise DexDataError(
                    f"Dex metadata does not exist: {path}. "
                    + "Run `uv run scripts/download_dex.py` first.",
                    path=path,
                )

            with path.open("r", encoding="utf-8") as file:
                data = expect_object(json.load(file))

            self._metadata = data

        return self._metadata

    def gen(self, number: int | None = None) -> GenerationDex:
        if number is None:
            number = self.latest_generation

        generation = self._generations.get(number)
        if generation is None:
            generation = GenerationDex(number=number, root=self.root)
            self._generations[number] = generation
        return generation

    def move(self, name: str, *, gen: int | None = None) -> Serializable:
        return self.gen(gen).move(name)

    def ability(self, name: str, *, gen: int | None = None) -> Serializable:
        return self.gen(gen).ability(name)

    def item(self, name: str, *, gen: int | None = None) -> Serializable:
        return self.gen(gen).item(name)

    def pokemon(self, name: str, *, gen: int | None = None) -> Serializable:
        return self.gen(gen).pokemon(name)

    def learnset(self, name: str, *, gen: int | None = None) -> Serializable:
        return self.gen(gen).learnset(name)

    def refresh(self) -> None:
        """Drop all cached JSON while preserving the singleton itself."""
        for generation in self._generations.values():
            generation.refresh()
        self._generations.clear()
        self._metadata = None

    def get_charge_moves(self, gen: int | None) -> frozenset[str]:
        if gen is None:
            raise ParserStateError("gen is not set", state="gen")
        return self.gen(gen).get_charge_moves()

    def move_volatile_status(self, name: str, *, gen: int) -> str | None:
        return self.gen(gen).move_volatile_status(name)

    def condition_duration(self, name: str, *, gen: int) -> int | None:
        return self.gen(gen).condition_duration(name)

    def is_charge_move(self, name: str, *, gen: int) -> bool:
        return self.gen(gen).is_charge_move(name)

    def is_volatile_copyable(self, name: str, *, gen: int) -> bool:
        return self.gen(gen).is_volatile_copyable(name)

    def is_contact_move(self, name: str, *, gen: int) -> bool:
        return self.gen(gen).is_contact_move(name)


dex = Dex()
