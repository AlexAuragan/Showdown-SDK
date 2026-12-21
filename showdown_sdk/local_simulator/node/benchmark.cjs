"use strict";

const { createHash } = require("node:crypto");
const { parseArgs } = require("node:util");
const { performance } = require("node:perf_hooks");
const { FORMATS, StandaloneBattle } = require("./simulator.cjs");
const engineVersion = require("pokemon-showdown/package.json").version;

function integer(value, name, minimum = 1) {
  const number = Number(value);
  if (!/^\d+$/.test(value) || !Number.isSafeInteger(number) || number < minimum) {
    throw new Error(`${name} must be an integer >= ${minimum}; got ${value}`);
  }
  return number;
}

// Round-robin active battles in one Node process. Concurrency means in-flight
// battles, not parallel CPU threads. Fail the complete run on any engine error.
async function benchmark({ format, seed, battles, concurrency, oracle, maxDecisions }) {
  if (!FORMATS.includes(format)) throw new Error(`Unsupported format: ${format}`);
  for (const [name, value, minimum] of [
    ["seed", seed, 0], ["battles", battles, 1], ["concurrency", concurrency, 1],
    ["maxDecisions", maxDecisions, 1],
  ]) {
    if (!Number.isSafeInteger(value) || value < minimum) {
      throw new Error(`${name} must be an integer >= ${minimum}`);
    }
  }
  if (concurrency > battles) throw new Error("concurrency must not exceed battles");
  const active = [];
  const results = [];
  let next = 0;
  const start = performance.now();
  const cpuStart = process.cpuUsage();
  function addBattle() {
    const index = next++;
    const battle = new StandaloneBattle({ format, seed, index, oracle, maxDecisions });
    active.push(battle);
    try {
      battle.start();
    } catch (error) {
      throw new Error(`Battle ${index}, seed ${seed}, format ${format} failed to start`, { cause: error });
    }
  }
  try {
    while (active.length < Math.min(concurrency, battles)) addBattle();
    while (active.length) {
      for (const battle of [...active]) {
        try {
          const result = battle.advance();
          if (!result) continue;
          results.push(result);
          await battle.close();
          active.splice(active.indexOf(battle), 1);
        } catch (error) {
          throw new Error(`Battle ${battle.index}, seed ${seed}, format ${format} failed`, { cause: error });
        }
        if (next < battles && active.length < concurrency) addBattle();
      }
    }
  } finally {
    await Promise.all(active.map(battle => battle.close()));
  }
  const seconds = (performance.now() - start) / 1000;
  const cpu = process.cpuUsage(cpuStart);
  results.sort((a, b) => a.index - b.index);
  const sum = key => results.reduce((total, result) => total + result[key], 0);
  return {
    engineVersion,
    nodeVersion: process.version,
    format, seed, battles, concurrency, oracle, maxDecisions,
    policy: "upstream RandomPlayerAI (move=0.7)",
    completed: results.length,
    p1Wins: results.filter(result => result.winner === "p1").length,
    p2Wins: results.filter(result => result.winner === "p2").length,
    ties: results.filter(result => result.winner === null).length,
    turns: sum("turns"),
    decisions: sum("decisions"),
    unavailableChoices: sum("unavailableChoices"),
    privateUpdates: sum("privateUpdates"),
    oracleSnapshots: sum("oracleSnapshots"),
    oracleBytes: sum("oracleBytes"),
    seconds,
    battlesPerSecond: results.length / seconds,
    decisionsPerSecond: sum("decisions") / seconds,
    cpuSeconds: (cpu.user + cpu.system) / 1e6,
    peakRssMiB: process.resourceUsage().maxRSS / 1024,
    digest: createHash("sha256").update(results.map(result => result.digest).join("\n")).digest("hex"),
  };
}

async function main() {
  const { values } = parseArgs({ options: {
    format: { type: "string", default: "gen4randombattle" },
    seed: { type: "string", default: "42" },
    battles: { type: "string", default: "100" },
    concurrency: { type: "string", default: "1" },
    oracle: { type: "boolean", default: false },
    "max-decisions": { type: "string", default: "10000" },
    help: { type: "boolean", default: false },
  } });
  if (values.help) {
    console.log("node benchmark.cjs [--format gen4randombattle] [--seed 42] [--battles 100] [--concurrency 1] [--oracle] [--max-decisions 10000]");
    return;
  }
  const options = {
    format: values.format,
    seed: integer(values.seed, "seed", 0),
    battles: integer(values.battles, "battles"),
    concurrency: integer(values.concurrency, "concurrency"),
    oracle: values.oracle,
    maxDecisions: integer(values["max-decisions"], "max-decisions"),
  };
  if (options.concurrency > options.battles) throw new Error("concurrency must not exceed battles");
  console.log(JSON.stringify(await benchmark(options), null, 2));
}

if (require.main === module) main().catch(error => {
  console.error(error);
  process.exitCode = 1;
});

module.exports = { benchmark };
