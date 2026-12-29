#!/usr/bin/env node
// Checks the lean Codex worker setup on both Macs. With --daily, which ratchet-inbox-relay.mjs
// passes every 15 minutes, only the first call after 06:40 that can check does so.
// Settings, in ~/.golems/worker-setup/config.json (no such file: --daily does nothing):
//   macs            [this Mac's name, the other Mac's ssh name]
//   inbox           absolute path of the file that gets the line
//   to              who the line is addressed to (default orc)
//   maxFullWorkers  full-setup workers in 24 hours that are worth a line alone (default 10)
// Exit 0: checked, whatever it found. Exit 2: could not check or write; the next run starts over.

import { spawnSync } from "node:child_process";
import { closeSync, fsyncSync, openSync, readFileSync, renameSync, statSync, writeFileSync } from "node:fs";
import { homedir } from "node:os";
import { isAbsolute, join } from "node:path";

import { compareParity, formatReport, validateSettings, VERSION_BINARIES } from "./t3-provider-parity-lib.mjs";

const DIR = join(homedir(), ".golems/worker-setup");
const CONFIG = join(DIR, "config.json");
const STATE = join(DIR, "state.json");
const READER = readFileSync(new URL("./worker-setup-read.py", import.meta.url), "utf8");
const READ = `export PATH="/opt/homebrew/bin:/usr/local/bin:$PATH"; python3 -I - ${VERSION_BINARIES.map((bin) => `'${bin}'`).join(" ")}`;

function config() {
  const { macs, inbox, to = "orc", maxFullWorkers = 10 } = JSON.parse(readFileSync(CONFIG, "utf8"));
  const name = (value) => typeof value === "string" && /^\w[\w.@-]*$/.test(value);
  if (!Array.isArray(macs) || macs.length !== 2 || !macs.every(name) || !name(to) || !Number.isFinite(maxFullWorkers) ||
      typeof inbox !== "string" || !isAbsolute(inbox)) throw new Error("bad config");
  return { macs, inbox, to, maxFullWorkers };
}

function readMac(mac, isLocal, unknown) {
  const [program, args] = isLocal ? ["/bin/sh", ["-c", READ]]
    : ["ssh", ["-o", "BatchMode=yes", "-o", "ConnectTimeout=8", mac, READ]];
  const result = spawnSync(program, args, { input: READER, encoding: "utf8", timeout: 120_000, killSignal: "SIGKILL", maxBuffer: 2 ** 26 });
  if (result.error || result.status === 255) return unknown(mac, "it does not answer");
  let read;
  try { read = result.status === 0 && JSON.parse(result.stdout); } catch {}
  if (!read) return unknown(mac, "its reader failed (needs Python 3.11 or later)");
  const value = (part) => ("value" in part ? part.value : unknown(mac, part.unknown));
  let settings = value(read.settings);
  try { if (settings !== undefined) validateSettings(settings, mac); } catch { settings = unknown(mac, "T3 settings have an unexpected shape"); }
  return { settings, loaded: value(read.loaded), fullSetup: value(read.fullSetup),
    versions: Object.fromEntries(VERSION_BINARIES.map((bin) => [bin, value(read.versions[bin])])) };
}

function differences(hosts, [a, b]) {
  const settingsDrift = a?.settings && b?.settings ? compareParity(a.settings, b.settings) : [];
  const versionDrift = VERSION_BINARIES.map((bin) => ({ path: `version ${bin}`, a: a?.versions[bin], b: b?.versions[bin] }))
    .filter((d) => d.a !== undefined && d.b !== undefined && d.a !== d.b);
  // formatReport redacts; its first and last lines are the heading and the fix.
  const show = (drift) => formatReport({ hosts, settingsDrift: [], versionDrift: [], ...drift }).split("\n").slice(1, -1).join(" ");
  return [...settingsDrift.map((d) => show({ settingsDrift: [d] })), ...versionDrift.map((d) => show({ versionDrift: [d] }))]
    .map((text) => `the Macs differ: ${text.replace(/\s+/g, " ").trim()}`);
}

function notAllowed(mac, loaded, allowed) {
  return Object.entries(loaded ?? {}).flatMap(([kind, names]) => names.filter((name) => !allowed[kind].includes(name))
    .map((name) => `${mac}: workers load ${kind}.${name}, not on the allow list`));
}

function fullSetupText(macs, read) {
  let total = 0;
  const parts = macs.map((mac, i) => {
    const rows = read[i]?.fullSetup;
    if (!rows) return `${mac} unknown`;
    const count = rows.reduce((sum, [, workers]) => sum + workers, 0);
    total += count;
    return `${mac} ${count}${rows.map(([lead, workers]) => `, ${lead ?? "lead unknown"}: ${workers}`).join("")}`;
  });
  const atLeast = macs.every((_, i) => read[i]?.fullSetup) ? "" : "at least ";
  return { total, text: `full-setup workers in 24 hours: ${atLeast}${total} (${parts.join("; ")})` };
}

// null (broken JSON) equals no result, so the next line is written rather than lost.
// Any other error stops the run: a state that cannot be replaced would repeat the line every 15 minutes.
function lastRun() {
  try { return JSON.parse(readFileSync(STATE, "utf8")); } catch (error) {
    if (error.code === "ENOENT") return { problems: [] };
    if (error instanceof SyntaxError) return null;
    throw error;
  }
}

function append(file, line) {
  const fd = openSync(file, "a+", 0o600);
  try {
    const before = readFileSync(file);
    const cutOff = before.length > 0 && before.at(-1) !== 10; // a killed writer's half line
    writeFileSync(fd, `${cutOff ? "\n" : ""}${line}\n`);
    fsyncSync(fd);
  } finally { closeSync(fd); }
}

try {
  const now = new Date();
  const day = now.toDateString(); // local date
  const daily = process.argv.includes("--daily");
  if (daily && (now.getHours() * 60 + now.getMinutes() < 6 * 60 + 40 || !statSync(CONFIG, { throwIfNoEntry: false }))) process.exit(0);
  const last = lastRun(); // after the lines above: a Mac without the check says nothing about a broken state
  if (daily && last?.day === day) process.exit(0);
  const { macs, inbox, to, maxFullWorkers } = config();
  const allowed = JSON.parse(readFileSync(new URL("../../standards/worker-setup.json", import.meta.url), "utf8"));
  const problems = [];
  const unknown = (mac, why) => void problems.push(`${mac}: unknown, ${why}`);
  const read = macs.map((mac, i) => readMac(mac, i === 0, unknown));
  const parts = read.flatMap((mac) => (mac ? [mac.settings, mac.loaded, mac.fullSetup, ...Object.values(mac.versions)] : []));
  if (parts.every((part) => part === undefined)) throw new Error("nothing could be read");
  problems.push(...differences(macs, read), ...macs.flatMap((mac, i) => notAllowed(mac, read[i]?.loaded, allowed)));
  problems.sort();

  const changed = JSON.stringify(last?.problems) !== JSON.stringify(problems);
  const full = fullSetupText(macs, read);
  const finding = !changed ? `nothing new, ${problems.length} open`
    : problems.join(" | ") || "good again: the Macs match and workers load only what is on the allow list";
  const line = `### @worker-setup → @${to} — ${new Date().toISOString()} ${finding} | ${full.text}`.replace(/[\x00-\x1f\x7f]+/g, " ");
  // Written before the line, so a full disk cannot repeat the line every 15 minutes. Published after
  // it: after a kill in between, the next run compares with the result before this one.
  // The name is this run's own. Two runs at the same moment may write the line twice; that is accepted.
  const staged = `${STATE}.${process.pid}.new`;
  writeFileSync(staged, JSON.stringify({ day, problems }), { mode: 0o600 });
  if (changed || full.total > maxFullWorkers) append(inbox, line);
  renameSync(staged, STATE);
  console.log(line);
} catch (error) {
  // The message could quote a settings file, so only the error's code is shown.
  console.error(`worker-setup: UNKNOWN, nothing checked or saved (${error.code ?? error.name}); see config.json, state.json and the inbox path`);
  process.exitCode = 2;
}
