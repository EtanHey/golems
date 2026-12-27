import { test, expect, afterEach } from "bun:test";
import { spawn } from "node:child_process";
import { once } from "node:events";
import { mkdirSync, mkdtempSync, readFileSync, readdirSync, rmSync, utimesSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";

const telemetry = join(import.meta.dir, "..", "stop-telemetry.mjs");
const limit = 8 * 1024 * 1024;
const scratch = [];
afterEach(() => {
  for (const dir of scratch.splice(0)) rmSync(dir, { recursive: true, force: true });
});

function fixture(size) {
  const dir = mkdtempSync(join(tmpdir(), "decisions-"));
  scratch.push(dir);
  const log = join(dir, "rows");
  const seed = "{}\n".padStart(size);
  writeFileSync(log, seed);
  writeFileSync(log + ".1", "older\n");
  return { dir, log, seed };
}

async function finishTogether(log, ...names) {
  const writers = names.map(name => {
    const child = spawn("node", [telemetry, name, "--", "node", "-e",
      'process.stdout.write("{}"); process.stdin.resume()'], {
      env: { PATH: process.env.PATH, STOP_TELEMETRY_LOG_PATH: log },
    });
    return { child, ready: once(child.stdout, "data"), done: once(child, "close") };
  });
  // Each wrapped command announces readiness and waits for EOF at the barrier.
  await Promise.all(writers.map(w => w.ready));
  for (const { child } of writers) child.stdin.end();
  for (const { done } of writers) expect(await done).toEqual([0, null]);
}

test("simultaneous finishes preserve both rows and replace only the older archive", async () => {
  const { dir, log, seed } = fixture(limit + 1);
  await finishTogether(log, "first", "second");
  expect(readdirSync(dir).sort()).toEqual(["rows", "rows.1"]);
  expect(readFileSync(log + ".1", "utf8") === seed).toBe(true);
  const rows = readFileSync(log, "utf8").trim().split("\n").map(JSON.parse);
  expect(rows.map(row => row.hook).sort()).toEqual(["first", "second"]);
}, 30000);

test("the row crossing the limit starts the new log", async () => {
  const { log, seed } = fixture(limit - 1);
  await finishTogether(log, "crossing");
  expect(readFileSync(log + ".1", "utf8") === seed).toBe(true);
  expect(JSON.parse(readFileSync(log, "utf8")).hook).toBe("crossing");
}, 30000);

test("small logs keep their history and previous archive", async () => {
  const { log, seed } = fixture(12);
  await finishTogether(log, "small");
  expect(readFileSync(log, "utf8").startsWith(seed)).toBe(true);
  expect(readFileSync(log + ".1", "utf8")).toBe("older\n");
}, 30000);

test("a busy rotation lock defers rotation without dropping a row", async () => {
  const { log, seed } = fixture(limit);
  mkdirSync(log + ".lock");
  await finishTogether(log, "busy");
  expect(readFileSync(log + ".1", "utf8")).toBe("older\n");
  expect(JSON.parse(readFileSync(log, "utf8").slice(seed.length)).hook).toBe("busy");
}, 30000);

test("an abandoned rotation lock does not disable the cap", async () => {
  const { log, seed } = fixture(limit);
  mkdirSync(log + ".lock");
  utimesSync(log + ".lock", 1, 1);
  await finishTogether(log, "recovered");
  expect(readFileSync(log + ".1", "utf8") === seed).toBe(true);
  expect(JSON.parse(readFileSync(log, "utf8")).hook).toBe("recovered");
}, 30000);
