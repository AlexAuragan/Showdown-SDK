"use strict";

const assert = require("node:assert/strict");
const { test } = require("node:test");
const { FORMATS, runBattle } = require("./simulator.cjs");
const { benchmark } = require("./benchmark.cjs");

const options = { format: "gen4randombattle", seed: 42, index: 0 };

test("same battle and oracle snapshot are repeatable", async () => {
  const first = await runBattle({ ...options, oracle: true });
  const second = await runBattle({ ...options, oracle: true });
  assert.deepEqual(first, second);
  assert.ok(first.turns > 0);
  assert.ok(first.decisions > 0);
  assert.ok(first.oracleSnapshots > 0);
  assert.ok(first.oracleBytes > 0);
  assert.ok(["p1", "p2", null].includes(first.winner));
  // Both full teams are available internally, even at the first request.
  const snapshot = first.firstOracle;
  assert.equal(snapshot.gameType, "singles");
  assert.deepEqual(snapshot.sides.map(side => side.id), ["p1", "p2"]);
  for (const side of snapshot.sides) {
    assert.equal(side.pokemon.length, 6);
    for (const pokemon of side.pokemon) {
      assert.equal(typeof pokemon.set.speciesId, "string");
      assert.ok(pokemon.hp > 0);
      assert.ok(pokemon.moveSlots.length > 0);
      assert.equal(typeof pokemon.item, "string");
      assert.equal(typeof pokemon.ability, "string");
      assert.equal(typeof pokemon.boosts.atk, "number");
      assert.ok(Array.isArray(pokemon.types));
    }
  }
});

test("oracle serialization does not alter outcomes or choices", async () => {
  const plain = await runBattle(options);
  const oracle = await runBattle({ ...options, oracle: true });
  assert.equal(plain.digest, oracle.digest);
  assert.equal(plain.decisions, oracle.decisions);
  assert.equal(plain.oracleSnapshots, 0);
  assert.equal(plain.firstOracle, null);
});

test("interleaving battles does not change results", async () => {
  const common = { format: options.format, seed: 42, battles: 6, oracle: false, maxDecisions: 10000 };
  const serial = await benchmark({ ...common, concurrency: 1 });
  const concurrent = await benchmark({ ...common, concurrency: 4 });
  assert.equal(serial.completed, 6);
  assert.equal(concurrent.completed, 6);
  assert.equal(serial.digest, concurrent.digest);
  assert.equal(serial.decisions, concurrent.decisions);
});

test("upstream simulator completes a seeded battle in each supported generation", async () => {
  for (const format of FORMATS) {
    const result = await runBattle({ ...options, format, oracle: true });
    assert.ok(result.turns > 0, format);
    assert.ok(result.oracleSnapshots > 0, format);
  }
});

test("decision limits fail explicitly", async () => {
  await assert.rejects(runBattle({ ...options, maxDecisions: 1 }), error => {
    assert.match(error.message, /Battle 0, seed 42, format gen4randombattle failed/);
    assert.match(error.cause.message, /Exceeded 1 decision requests/);
    return true;
  });
});


test("private Struggle activation is delivered to its player", async () => {
  // Reproduces the first failure in the seed-42 thousand-battle stress run.
  const result = await runBattle({ ...options, index: 123, oracle: true });
  assert.ok(result.privateUpdates > 0);
  assert.ok(result.turns > 0);
});
