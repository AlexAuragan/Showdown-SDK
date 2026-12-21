"use strict";

// Versioned, line-delimited JSON on stdout; diagnostics go to stderr.
const readline = require("node:readline");
const { extractChannelMessages } = require("pokemon-showdown/dist/sim/battle");
const { BatchStream, seedFor } = require("./simulator.cjs");
const { serializeRequestState } = require("./oracle.cjs");

const SIDES = ["p1", "p2"];
const battles = new Map();

function collect(session) {
  const lines = { p1: [], p2: [] };
  let end = null;
  let decision = false;
  for (const { type, data } of session.stream.takeMessages()) {
    if (type === "update") {
      const channels = extractChannelMessages(data, [1, 2]);
      lines.p1.push(...channels[1]);
      lines.p2.push(...channels[2]);
    } else if (type === "sideupdate") {
      const [side, ...privateLines] = data.split("\n");
      if (!SIDES.includes(side)) throw new Error(`Invalid side: ${side}`);
      for (let line of privateLines) {
        if (!line) continue;
        if (line.startsWith("|request|")) {
          const request = JSON.parse(line.slice(9));
          if (request.side.id !== side) throw new Error("Request side mismatch");
          request.rqid = ++session.rqid;
          line = "|request|" + JSON.stringify(request);
          if (!request.wait) decision = true;
        }
        lines[side].push(line);
      }
    } else if (type === "end") {
      const result = JSON.parse(data);
      end = { winner: result.winner || null, turns: result.turns };
      session.ended = true;
    } else {
      throw new Error(`Unexpected engine message: ${type}`);
    }
  }
  return {
    lines,
    end,
    oracle: session.oracle && decision ? serializeRequestState(session.stream.battle) : null,
  };
}

async function command(message) {
  if (message.version !== 1) throw new Error("Unsupported IPC version");
  if (message.op === "ping") return { version: 1 };
  const id = message.battle;
  if (typeof id !== "string" || !id) throw new Error("Missing battle id");
  if (message.op === "start") {
    if (battles.has(id)) throw new Error("Duplicate battle id");
    if (message.format !== "gen4randombattle") throw new Error("Only Gen 4 Random Battle is supported");
    if (!Number.isSafeInteger(message.seed) || !Number.isSafeInteger(message.index)) throw new Error("Invalid seed/index");
    const session = { stream: new BatchStream(), oracle: message.oracle, rqid: 0, ended: false };
    battles.set(id, session);
    session.stream.write([
      `>start ${JSON.stringify({ formatid: message.format, seed: seedFor(message.seed, message.index, "engine") })}`,
      ...SIDES.map(side => `>player ${side} ${JSON.stringify({
        name: side,
        seed: seedFor(message.seed, message.index, `${side}-team`),
      })}`),
    ].join("\n"));
    return collect(session);
  }
  const session = battles.get(id);
  if (message.op === "dispose") {
    if (session) {
      battles.delete(id);
      await session.stream.writeEnd();
    }
    return {};
  }
  if (!session || session.ended) throw new Error("No active battle");
  if (message.op !== "choose") throw new Error(`Unknown operation: ${message.op}`);
  if (!SIDES.includes(message.side) || typeof message.choice !== "string" ||
      !/^(?:move|switch) [1-9][0-9]*$/.test(message.choice)) throw new Error("Invalid choice command");
  session.stream.write(`>${message.side} ${message.choice}`);
  return collect(session);
}

async function main() {
  const input = readline.createInterface({ input: process.stdin, crlfDelay: Infinity });
  try {
    for await (const line of input) {
      let response;
      try {
        response = { ok: true, result: await command(JSON.parse(line)) };
      } catch (error) {
        response = { ok: false, error: error.stack || String(error) };
      }
      if (!process.stdout.write(JSON.stringify(response) + "\n")) {
        await new Promise(resolve => process.stdout.once("drain", resolve));
      }
    }
  } finally {
    for (const session of battles.values()) await session.stream.writeEnd();
  }
}

main().catch(error => { console.error(error); process.exitCode = 1; });
