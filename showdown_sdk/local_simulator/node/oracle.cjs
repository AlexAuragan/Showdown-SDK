"use strict";

// Snapshot schema migrated from pokemon-showdown-unlocked's
// serializeRequestState (fb4e99164bfb231f448e183c0f02a0da1b5a31d8).
// This is an observation adapter, not an implementation of battle mechanics.
function serializeVolatiles(pokemon) {
  return Object.fromEntries(Object.entries(pokemon.volatiles).map(([id, state]) => [
    id,
    id === "twoturnmove" ? { move: state.move?.id || state.move || "" } : {},
  ]));
}

function serializePokemon(pokemon) {
  return {
    set: {
      name: pokemon.name,
      speciesId: pokemon.baseSpecies.id,
      level: pokemon.level,
      moves: pokemon.set.moves,
      shiny: !!pokemon.set.shiny,
      pokeball: pokemon.pokeball,
    },
    speciesState: { id: pokemon.species.id },
    details: pokemon.details,
    gender: pokemon.gender,
    hp: pokemon.hp,
    maxhp: pokemon.maxhp,
    fainted: pokemon.fainted,
    isActive: pokemon.isActive,
    status: pokemon.status,
    types: pokemon.types,
    transformed: pokemon.transformed,
    boosts: {
      atk: pokemon.boosts.atk,
      def: pokemon.boosts.def,
      spa: pokemon.boosts.spa,
      spd: pokemon.boosts.spd,
      spe: pokemon.boosts.spe,
      accuracy: pokemon.boosts.accuracy,
      evasion: pokemon.boosts.evasion,
    },
    baseStoredStats: {
      hp: pokemon.baseStoredStats.hp,
      atk: pokemon.baseStoredStats.atk,
      def: pokemon.baseStoredStats.def,
      spa: pokemon.baseStoredStats.spa,
      spd: pokemon.baseStoredStats.spd,
      spe: pokemon.baseStoredStats.spe,
    },
    storedStats: {
      atk: pokemon.storedStats.atk,
      def: pokemon.storedStats.def,
      spa: pokemon.storedStats.spa,
      spd: pokemon.storedStats.spd,
      spe: pokemon.storedStats.spe,
    },
    baseAbility: pokemon.baseAbility,
    ability: pokemon.ability,
    item: pokemon.item,
    moveSlots: pokemon.moveSlots.map(({ id, pp, maxpp, disabled }) => ({
      id, pp, maxpp, disabled,
    })),
    volatiles: serializeVolatiles(pokemon),
  };
}

// Return JSON immediately so later engine mutations cannot change the snapshot.
function serializeRequestState(battle) {
  return JSON.stringify({
    turn: battle.turn,
    gameType: battle.gameType,
    requestState: battle.requestState,
    reportPercentages: battle.reportPercentages,
    field: {
      weather: battle.field.weather,
      pseudoWeather: Object.fromEntries(
        Object.keys(battle.field.pseudoWeather).map(id => [id, {}]),
      ),
    },
    sides: battle.sides.map(side => ({
      id: side.id,
      pokemonLeft: side.pokemonLeft,
      sideConditions: Object.fromEntries(
        Object.entries(side.sideConditions).map(([id, condition]) => [
          id, { layers: condition.layers ?? 1 },
        ]),
      ),
      pokemon: side.pokemon.map(serializePokemon),
    })),
  });
}

module.exports = { serializeRequestState };
