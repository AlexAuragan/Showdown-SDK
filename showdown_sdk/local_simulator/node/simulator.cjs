"use strict";

const { createHash } = require("node:crypto");
const { BattleStream } = require("pokemon-showdown");
// Upstream's example policy already understands move/switch requests. Reuse it
// rather than implementing a second set of legal-action rules for the benchmark.
const { RandomPlayerAI } = require("pokemon-showdown/dist/sim/tools/random-player-ai");
const { serializeRequestState } = require("./oracle.cjs");

const FORMATS = [1, 2, 3, 4].map(gen => `gen${gen}randombattle`);
const SIDES = ["p1", "p2"];

function seedFor(seed, index, label) {
  const hash = createHash("sha256").update(`${seed}:${index}:${label}`).digest();
  return [0, 2, 4, 6].map(offset => hash.readUInt16BE(offset)).join(",");
}

// The pinned BattleStream calls pushMessage synchronously during write().
// Capture one batch without creating additional asynchronous player streams.
// This internal hook is deliberately confined to the feasibility prototype.
class BatchStream extends BattleStream {
  constructor() {
    super({ noCatch: true });
    this.messages = [];
  }

  pushMessage(type, data) {
    this.messages.push({ type, data });
  }

  takeMessages() {
    const messages = this.messages;
    this.messages = [];
    return messages;
  }
}

class StandaloneBattle {
  constructor({ format, seed, index, oracle = false, retainFirstOracle = false, maxDecisions = 10000 }) {
    if (!FORMATS.includes(format)) {
      throw new Error(`Prototype only supports ${FORMATS.join(", ")}; got ${format}`);
    }
    this.format = format;
    this.seed = seed;
    this.index = index;
    this.oracle = oracle;
    this.retainFirstOracle = retainFirstOracle;
    this.maxDecisions = maxDecisions;
    this.stream = new BatchStream();
    this.choices = new Map();
    this.players = new Map(SIDES.map(side => [side, new RandomPlayerAI({
      write: choice => {
        if (this.choices.has(side)) throw new Error(`Duplicate choice for ${side}`);
        this.choices.set(side, choice);
      },
    }, { seed: seedFor(seed, index, `${side}-policy`), move: 0.7 })]));
    this.decisions = 0;
    this.unavailableChoices = 0;
    this.privateUpdates = 0;
    this.oracleSnapshots = 0;
    this.oracleBytes = 0;
    this.firstOracle = null;
    this.result = null;
    this.closed = false;
  }

  start() {
    this.stream.write([
      `>start ${JSON.stringify({ formatid: this.format, seed: seedFor(this.seed, this.index, "engine") })}`,
      ...SIDES.map(side => `>player ${side} ${JSON.stringify({
        name: side,
        seed: seedFor(this.seed, this.index, `${side}-team`),
      })}`),
    ].join("\n"));
  }

  // Process only the requests addressed to each policy. Full snapshots are
  // deliberately separate and never reach RandomPlayerAI.
  advance() {
    if (this.result) throw new Error("Battle is already complete");
    const messages = this.stream.takeMessages();
    this.choices.clear();
    let end = null;
    let snapshot = null;
    for (const { type, data } of messages) {
      if (type === "update") continue;
      if (type === "end") {
        if (end) throw new Error("Duplicate battle end");
        end = JSON.parse(data);
        continue;
      }
      if (type !== "sideupdate") throw new Error(`Unexpected simulator message: ${type}`);
      const [side, ...lines] = data.split("\n");
      const player = this.players.get(side);
      if (!player) throw new Error(`Unexpected player: ${side}`);
      for (const line of lines) {
        if (line.startsWith("|error|")) {
          const detail = line.slice("|error|".length);
          // Upstream retries an unavailable choice when a new request arrives.
          // Count these explicitly; other engine errors are fatal.
          if (detail.startsWith("[Unavailable choice]")) this.unavailableChoices++;
          player.receiveError(new Error(detail));
        } else if (line.startsWith("|request|")) {
          const request = JSON.parse(line.slice("|request|".length));
          if (request.wait) continue;
          if (request.side.id !== side) throw new Error(`Request side mismatch: ${side}`);
          if (this.oracle && snapshot === null) {
            snapshot = serializeRequestState(this.stream.battle);
            this.oracleSnapshots++;
            this.oracleBytes += Buffer.byteLength(snapshot);
            if (this.retainFirstOracle && this.firstOracle === null) this.firstOracle = JSON.parse(snapshot);
          }
          if (++this.decisions > this.maxDecisions) {
            throw new Error(`Exceeded ${this.maxDecisions} decision requests`);
          }
          player.receiveRequest(request);
          if (!this.choices.has(side)) throw new Error(`No choice returned for ${side}`);
        } else if (line.startsWith("|")) {
          // Side.send() also emits private protocol events (e.g. Struggle).
          // Deliver them unchanged to the addressed upstream player, not the
          // other player. The example AI logs these and only acts on requests.
          this.privateUpdates++;
          player.receiveLine(line);
        } else if (line !== "") {
          throw new Error(`Malformed side message for ${side}: ${line}`);
        }
      }
    }
    if (end) {
      if (this.choices.size) throw new Error("Decision requested after battle end");
      if (!["p1", "p2", ""].includes(end.winner)) throw new Error(`Unexpected winner: ${end.winner}`);
      this.result = {
        index: this.index,
        engineSeed: seedFor(this.seed, this.index, "engine"),
        winner: end.winner || null,
        turns: end.turns,
        decisions: this.decisions,
        unavailableChoices: this.unavailableChoices,
        privateUpdates: this.privateUpdates,
        oracleSnapshots: this.oracleSnapshots,
        oracleBytes: this.oracleBytes,
        digest: createHash("sha256").update(JSON.stringify({
          winner: end.winner,
          turns: end.turns,
          teams: [end.p1team, end.p2team],
          input: end.inputLog,
        })).digest("hex"),
      };
      return this.result;
    }
    if (!this.choices.size) throw new Error("Simulator made no progress and requested no choices");
    this.stream.write([...this.choices].map(([side, choice]) => `>${side} ${choice}`).join("\n"));
    return null;
  }

  async close() {
    if (!this.closed) {
      this.closed = true;
      await this.stream.writeEnd();
    }
  }
}

async function runBattle(options) {
  const battle = new StandaloneBattle({ ...options, retainFirstOracle: true });
  try {
    battle.start();
    while (!battle.advance()) { /* run the next engine batch */ }
    return { ...battle.result, firstOracle: battle.firstOracle };
  } catch (error) {
    throw new Error(`Battle ${options.index}, seed ${options.seed}, format ${options.format} failed`, { cause: error });
  } finally {
    await battle.close();
  }
}

module.exports = { BatchStream, FORMATS, StandaloneBattle, runBattle, seedFor };
