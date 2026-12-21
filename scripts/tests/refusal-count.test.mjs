import { afterEach, expect, test } from "bun:test";
import { spawnSync } from "node:child_process";
import { mkdtempSync, readFileSync, rmSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import path from "node:path";
import { fileURLToPath } from "node:url";

const repo = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "../..");
const script = path.join(repo, "scripts/guards/refusal-count.mjs");
const fixture = path.join(repo, "scripts/guards/fixtures/reported-2026-12-22.jsonl");
const dirs = [];
afterEach(() => dirs.splice(0).forEach(d => rmSync(d, { recursive: true, force: true })));

const run = (...args) => spawnSync(process.execPath, [script, ...args], { encoding: "utf8", env: { ...process.env, GOLEMS_GUARD_DECISIONS_DIR: path.join(repo, "docs.local", "no-such-guard-decisions") } });

test("the committed fixture counts 12 reported refusals, by guard and rule", () => {
  const r = run("--fixture", fixture);
  expect(r.status).toBe(0);
  expect(r.stdout).toBe([
    "2026-12-22",
    "guard                     rule                        count",
    "git-guardian              gg.reset-hard                   2",
    "git-guardian              gg.script-file-rerun            2",
    "human-confirm-gate        hc.huddle-ask                   2",
    "block-dangerous-commands  bdc.push                        1",
    "block-dangerous-commands  bdc.push-unnamed-branch         1",
    "git-guardian              gg.commit-message-deletion      1",
    "git-guardian              gg.runtime-log-path             1",
    "git-guardian              gg.unchecked                    1",
    "secret-read-guard         srg.secret-read                 1",
    "total                                                    12",
    "",
  ].join("\n"));
  expect(run("--fixture", fixture, "--total").stdout).toBe("12\n");
});

test("fixture rows carry only guard, rule and a generic description: no paths or command text", () => {
  const rows = readFileSync(fixture, "utf8").trim().split("\n").map(l => JSON.parse(l));
  expect(rows.length).toBe(12);
  for (const row of rows) {
    expect(Object.keys(row).sort()).toEqual(["basis", "day", "description", "guard", "rule"]);
    expect(row.description).not.toMatch(/\/Users\/|~\/|\$HOME|\.config|sk-|token=/);
  }
});

test("record files count per day, skip junk, filter by day and give one total", () => {
  const d = mkdtempSync(path.join(tmpdir(), "refusal-count-"));
  dirs.push(d);
  const rec = (guard, rule) => JSON.stringify({ ts: "x", host: "mbp", guard, rule, harness: "claude", tool: "Bash", input_sha256: "0".repeat(64) });
  writeFileSync(path.join(d, "2026-12-21.jsonl"), `${rec("tmp-block", "tb.tmp-write")}\nnot json\n`);
  writeFileSync(path.join(d, "2026-12-22.jsonl"), `${rec("git-guardian", "gg.reset-hard")}\n${rec("git-guardian", "gg.reset-hard")}\n`);
  writeFileSync(path.join(d, "notes.txt"), "ignored\n");
  const all = run("--dir", d);
  expect(all.status).toBe(0);
  expect(all.stderr).toContain("skipped 1 line");
  expect(all.stdout).toContain("2026-12-21\n");
  expect(all.stdout).toContain("git-guardian  gg.reset-hard      2");
  expect(all.stdout.trim().endsWith("all days total 3")).toBe(true);
  expect(run("--dir", d, "--day", "2026-12-22", "--total").stdout).toBe("2\n");
  expect(run("--dir", path.join(d, "missing")).stdout).toBe("no deny records\ntotal 0\n");
  expect(run("--day", "yesterday").status).toBe(2);
});
