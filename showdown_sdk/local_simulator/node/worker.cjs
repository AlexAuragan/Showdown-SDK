"use strict";

// Versioned, line-delimited JSON on stdout; diagnostics go to stderr.
const readline = require("node:readline");
const { Dex, TeamValidator, Teams } = require("pokemon-showdown");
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
      for (const channel of [channels[1], channels[2]]) {
        for (const line of channel) {
          if (line.startsWith("|turn|")) {
            const turn = Number(line.slice("|turn|".length));
            if (Number.isInteger(turn)) session.lastTurn = turn;
          }
        }
      }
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
          if (!request.wait && !request.teamPreview) decision = true;
        }
        lines[side].push(line);
      }
    } else if (type === "end") {
      const result = JSON.parse(data);
      const p1team = Array.isArray(result.p1team)
        ? Teams.pack(result.p1team)
        : result.p1team ?? null;
      const p2team = Array.isArray(result.p2team)
        ? Teams.pack(result.p2team)
        : result.p2team ?? null;
      end = {
        winner: result.winner || null,
        turns: session.lastTurn ?? 0,
        engine_turns: result.turns,
        seed: result.seed ?? null,
        p1team,
        p2team,
      };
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

function resolveFormat(name) {
  if (typeof name !== "string" || !name.trim()) throw new Error("Missing format");
  const format = Dex.formats.get(Dex.formats.validate(name), true);
  const gen = Dex.forFormat(format).gen;
  if (!format.exists || format.effectType !== "Format" || gen < 1 || gen > 4 || format.gameType !== "singles") {
    throw new Error(`Expected a Gen 1–4 singles format: ${name}`);
  }
  return format;
}

function unpackTeam(packed) {
  if (typeof packed !== "string" || !packed) throw new Error("Expected a non-empty packed team");
  const team = Teams.unpack(packed);
  if (!team || !team.length) throw new Error("Invalid packed team");
  return team;
}

function checkedTeam(format, packed, side) {
  // Generated-team formats do not accept explicit teams.
  if (format.team && packed === "") return undefined;
  const team = packed === "" ? null : unpackTeam(packed);
  const reasons = new TeamValidator(format).validateTeam(team);
  if (reasons) throw new Error(`${side} team rejected:\n${reasons.join("\n")}`);
  return team ? Teams.pack(team) : undefined;
}

function generateTeam(format, message) {
  if (format.team) throw new Error("Format already generates its own teams");
  if (!Number.isSafeInteger(message.seed) || !Number.isSafeInteger(message.index) ||
      !Number.isSafeInteger(message.attempts) || message.attempts < 1) throw new Error("Invalid seed/index/attempts");
  const validator = new TeamValidator(format);
  const gen = Dex.forFormat(format).gen;
  let reasons;
  for (let attempt = 0; attempt < message.attempts; attempt++) {
    // Candidate sets come entirely from Showdown's own random team generator.
    // The target format's validator (not the SDK) determines legality.
    const team = Teams.generate(`gen${gen}randombattle`, {
      seed: seedFor(message.seed, message.index, `candidate-${attempt}`),
    }).slice(0, validator.ruleTable.maxTeamSize);
    reasons = validator.validateTeam(team);
    if (!reasons) return { team: Teams.pack(team) };
  }
  throw new Error(`No legal generated team for ${format.name} after ${message.attempts} attempts:\n${reasons.join("\n")}`);
}

async function command(message) {
  if (message.version !== 1) throw new Error("Unsupported IPC version");
  if (message.op === "ping") return { version: 1 };
  if (message.op === "format") {
    const format = resolveFormat(message.format);
    return { gen: Dex.forFormat(format).gen, generated_team: Boolean(format.team) };
  }
  if (message.op === "validate_team") {
    const format = resolveFormat(message.format);
    const reasons = new TeamValidator(format).validateTeam(unpackTeam(message.team));
    return { reasons: reasons || [] };
  }
  if (message.op === "generate_team") {
    return generateTeam(resolveFormat(message.format), message);
  }
  const id = message.battle;
  if (typeof id !== "string" || !id) throw new Error("Missing battle id");
  if (message.op === "start") {
    if (battles.has(id)) throw new Error("Duplicate battle id");
    const format = resolveFormat(message.format);
    const teams = {
      p1: checkedTeam(format, message.p1_team ?? "", "p1"),
      p2: checkedTeam(format, message.p2_team ?? "", "p2"),
    };
    if (!Number.isSafeInteger(message.seed) || !Number.isSafeInteger(message.index)) throw new Error("Invalid seed/index");
    const session = { stream: new BatchStream(), oracle: message.oracle, rqid: 0, ended: false, lastTurn: null };
    battles.set(id, session);
    const formatid = format.id + (format.customRules ? "@@@" + format.customRules.join(",") : "");
    session.stream.write(`>start ${JSON.stringify({ formatid, seed: seedFor(message.seed, message.index, "engine") })}`);
    // Normalize observation only: the SDK expects opponent HP percentages,
    // including in debug/custom formats that normally expose exact HP.
    // Configure the engine's own reporting before any player is added.
    session.stream.battle.reportExactHP = false;
    session.stream.battle.reportPercentages = true;
    session.stream.battle.debugMode = false;
    session.stream.write(SIDES.map(side => `>player ${side} ${JSON.stringify({
        name: side,
        team: teams[side],
        seed: seedFor(message.seed, message.index, `${side}-team`),
      })}`).join("\n"));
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
      !/^(?:(?:move|switch) [1-9][0-9]*|team [1-9][0-9]*(?:,[1-9][0-9]*)*)$/.test(message.choice)) throw new Error("Invalid choice command");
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
