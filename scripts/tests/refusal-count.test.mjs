import { afterEach, expect, test } from "bun:test";
import { spawnSync } from "node:child_process";
import { chmodSync, mkdirSync, mkdtempSync, readFileSync, rmSync, symlinkSync, writeFileSync } from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";
import { LEDGERS } from "../guards/refusal-count.mjs";

const repo = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "../..");
const script = path.join(repo, "scripts/guards/refusal-count.mjs");
const fixture = path.join(repo, "scripts/guards/fixtures/reported-2026-12-22.jsonl");
const scratch = path.join(repo, "docs.local", "refusal-count-tests");
const dirs = [];
afterEach(() => dirs.splice(0).forEach(d => {
  try { chmodSync(path.join(d, "git-guardian-ledger.jsonl"), 0o600); } catch { /* not there */ }
  rmSync(d, { recursive: true, force: true });
}));

const ledgerEnv = Object.fromEntries(LEDGERS.map(l => [l.env, path.join(scratch, "no-such-ledger")]));
const run = (...args) => spawnSync(process.execPath, [script, ...args], { encoding: "utf8", env: { ...process.env, ...ledgerEnv } });
const dir = () => { mkdirSync(scratch, { recursive: true }); const d = mkdtempSync(path.join(scratch, "logs-")); dirs.push(d); return d; };
const v1 = (guard, rule, ts = "2026-12-22T09:00:00+02:00", extra = {}) =>
  `\n${JSON.stringify({ v: 1, ts, guard, rule, harness: "claude", tool: "shell", ...extra })}\n`;

const TAIL = [
  "One tool call can be refused by more than one guard: these count refusals, not calls.",
  "",
];
const NOT_COUNTED = [
  "not counted (tool-policy guards that keep no refusal record):",
  "  tmp-block",
  "  m1-window-gate",
  "  collab-guard",
  "  daemon-gate-precheck",
  "  merge-gate",
  "  thread-group-gate",
  "  thread-settle-gate",
  "  model-pin-gate",
  "  reviewer-order-gate",
  "  agent-routing-reload-gate (its ledger records fail-open allows, not refusals)",
  "  worker-permission (PermissionRequest)",
  "  the launcher's own denials (hook missing, broken or timed out)",
  "  the Codex adapter's own denials (codex-policy-hook.py: check couldn't run, timeout, patch transport, config patch, missing cwd, PermissionRequest)",
];

test("account binds rulings to source records and conserves partial daily totals", () => {
  const d = dir();
  const file = path.join(d, "git-guardian-ledger.jsonl");
  const rules = path.join(d, "rulings.json");
  const a = v1("git-guardian", "gg.clean");
  const b = v1("git-guardian", "gg.clean", "2026-12-22T09:01:00+02:00");
  writeFileSync(file, a + b + "broken\n");
  const account = (label, ...args) => JSON.parse(run("--dir", d, "--account", label, ...args).stdout);
  const initial = account("one");
  expect(initial.bad).toBe(1);
  expect(initial.missing.length).toBe(5);
  expect(initial.incomplete).toBe(true);
  expect(initial.decisions[0].reason).toBe("unmatched");
  const [first, second] = initial.decisions;
  const allow = { id: first.id, expected: "allow" };
  const refuse = { id: second.id, expected: "refuse" };
  const score = (entries, label = "one") => {
    writeFileSync(rules, JSON.stringify(entries));
    return account(label, "--rulings", rules);
  };
  const scored = score([allow, refuse]);
  expect(scored.groups).toEqual([{ day: "2026-12-22", guard: "git-guardian", rule: "gg.clean",
    count: 2, right: 1, wrong: 1, unresolved: 0 }]);
  expect(scored.incomplete).toBe(true);
  expect(score([allow], "two").unmatched).toEqual([first.id]);
  expect(score([allow, { ...allow, expected: "refuse" }]).decisions[0].reason).toBe("ambiguous");
  writeFileSync(file, b + b);
  const duplicate = score([allow, refuse]);
  expect(duplicate.unmatched).toEqual([first.id]);
  expect(duplicate.totals).toEqual({ count: 2, right: 0, wrong: 0, unresolved: 2 });
  expect(duplicate.decisions.map(r => r.reason)).toEqual(["ambiguous", "ambiguous"]);
  writeFileSync(rules, JSON.stringify([{ ...allow, expected: "unknown" }]));
  expect(run("--dir", d, "--account", "one", "--rulings", rules).status).toBe(2);
  expect(run("--dir", d, "--rulings", rules).status).toBe(2);
});

test("reports and absent ledgers never imply complete measurement", () => {
  const report = JSON.parse(run("--fixture", fixture, "--account", "reports").stdout);
  expect(report.source).toBe("fixture");
  expect(report.incomplete).toBe(true);
  expect(report.totals.unresolved).toBe(12);
  const empty = JSON.parse(run("--dir", dir(), "--account", "empty").stdout);
  expect(empty.missing.length).toBe(6);
  expect(empty.incomplete).toBe(true);
  expect(empty.decisions).toEqual([]);
});

test("the committed fixture counts the 12 reported refusals by guard and rule, and names what is not counted", () => {
  const r = run("--fixture", fixture);
  expect(r.status).toBe(0);
  expect(r.stderr).toBe("");
  expect(r.stdout).toBe([
    "2026-12-22",
    "guard                     rule                     count",
    "git-guardian              other                        3",
    "human-confirm-gate        hc.unchecked                 3",
    "git-guardian              gg.reset-hard                2",
    "block-dangerous-commands  bdc.push-unnamed-branch      1",
    "git-guardian              gg.delete-files              1",
    "git-guardian              gg.secret-file-write         1",
    "secret-read-guard         secret-read                  1",
    "total                                                 12",
    "",
    ...TAIL,
    ...NOT_COUNTED,
    "",
  ].join("\n"));
  expect(run("--fixture", fixture, "--total").stdout).toBe("12\n");
});

test("fixture rows use rule ids their guard can write, and carry no paths or command values", () => {
  const rows = readFileSync(fixture, "utf8").trim().split("\n").map(l => JSON.parse(l));
  expect(rows.length).toBe(12);
  for (const row of rows) {
    expect(Object.keys(row).sort()).toEqual(["basis", "day", "description", "guard", "rule"]);
    const ledger = LEDGERS.find(l => l.guard === row.guard);
    expect(row.rule === "other" || ledger.rules.includes(row.rule)).toBe(true);
    expect(row.description).not.toMatch(/\/Users\/|~\/|\$HOME|\.config|sk-|token=/);
  }
});

test("the six ledgers: both schemas, per day from the record's own time, bad lines skipped and counted", () => {
  const d = dir();
  writeFileSync(path.join(d, "git-guardian-ledger.jsonl"),
    v1("git-guardian", "gg.reset-hard") + v1("git-guardian", "gg.reset-hard", "2026-12-21T23:59:00+02:00")
    + v1("git-guardian", "gg.made-up") + v1("git-guardian", "gg.reset-hard", undefined, { v: 2 })
    + v1("human-confirm-gate", "hc.unchecked") + '\n{"v":1,"ts":"2026-12-22T09:0' + v1("git-guardian", "gg.clean"));
  writeFileSync(path.join(d, "block-dangerous-commands-ledger.jsonl"),
    v1("block-dangerous-commands", "bdc.browser", undefined, { harness: "telnet" }));
  writeFileSync(path.join(d, "secret-read-guard-ledger.jsonl"), [
    JSON.stringify({ ts: "2026-12-22T10:00:00.1+02:00", input_sha256: "0".repeat(64), rule: "secret-read" }),
    JSON.stringify({ ts: "2026-12-22T10:00:00+02:00", tool: "mcp__x__y", kind: "k", input_sha256: "0", rule: "mcp-result-value" }),
    JSON.stringify({ v: 1, ts: "2026-12-22T10:00:00+02:00", guard: "secret-read-guard", rule: "secret-read", harness: "claude", tool: "shell" }),
    "not json", "null", "[1]", "",
  ].join("\n"));
  writeFileSync(path.join(d, "antigravity-brief-gate-ledger.jsonl"),
    `${JSON.stringify({ ts: "2026-12-22T11:00:00+02:00", rule: "checks-24", input_sha256: "0" })}\n`);
  const r = run("--dir", d);
  expect(r.status).toBe(0);
  // made-up rule -> other; v:2, wrong guard, cut-off line, bad harness, v1 in an old ledger, 3 junk = 8 bad.
  expect(r.stderr).toBe("refusal-count: skipped 8 bad line(s)\n");
  expect(r.stdout).toContain("2026-12-21\nguard                     rule           count\ngit-guardian              gg.reset-hard      1\n");
  expect(r.stdout).toContain("antigravity-brief-gate    checks-24          1\n");
  expect(r.stdout).toContain("git-guardian              other              1\n");
  expect(r.stdout).toContain("secret-read-guard         secret-read        1\n");
  expect(r.stdout).toContain("all days total 6\n\nincomplete: 2 of 6 ledgers missing or unavailable (listed below)\n");
  expect(r.stdout).toContain([
    "ledgers (refusal lines, all days)",
    "git-guardian              4",
    `human-confirm-gate        no record (looked for ${path.join(d, "human-confirm-gate-ledger.jsonl")})`,
    "block-dangerous-commands  0",
    "secret-read-guard         1",
    `heredoc-guard             no record (looked for ${path.join(d, "heredoc-guard-ledger.jsonl")})`,
    "antigravity-brief-gate    1",
  ].join("\n"));
  const total = run("--dir", d, "--day", "2026-12-22", "--total");
  expect(total.stdout).toBe("5 incomplete\n");
  expect(total.stderr).toContain("refusal-count: heredoc-guard no record (looked for ");
});

test("the brief gate's check 6 (a throwaway proof that misses a condition) is counted by name", () => {
  const d = dir();
  writeFileSync(path.join(d, "antigravity-brief-gate-ledger.jsonl"),
    `${JSON.stringify({ ts: "2026-12-24T11:00:00+02:00", rule: "checks-6", input_sha256: "0" })}\n`);
  expect(run("--dir", d).stdout).toMatch(/^antigravity-brief-gate +checks-6 +1$/m);
});

test("a missing ledger prints no record and its path, never 0, and the total says incomplete", () => {
  const d = dir();
  const none = run("--dir", d);
  expect(none.stdout.startsWith("no refusals in the ledgers that exist\n\nincomplete: 6 of 6 ledgers")).toBe(true);
  expect(none.stdout).toContain(`git-guardian              no record (looked for ${path.join(d, "git-guardian-ledger.jsonl")})\n`);
  expect(none.stdout).not.toMatch(/ 0\n/);
  expect(run("--dir", d, "--total").stdout).toBe("no record incomplete\n");
  for (const l of LEDGERS) writeFileSync(path.join(d, l.file), "");
  expect(run("--dir", d, "--total").stdout).toBe("0\n");
  expect(run("--dir", d).stdout).not.toContain("incomplete");
  expect(run("--day", "yesterday").status).toBe(2);
});

test("a linked, unreadable or odd ledger is reported by name as unavailable and the rest is still counted", () => {
  const d = dir();
  for (const l of LEDGERS) writeFileSync(path.join(d, l.file), "");
  const elsewhere = path.join(d, "elsewhere.jsonl");
  writeFileSync(elsewhere, v1("block-dangerous-commands", "bdc.browser"));
  rmSync(path.join(d, "block-dangerous-commands-ledger.jsonl"));
  symlinkSync(elsewhere, path.join(d, "block-dangerous-commands-ledger.jsonl"));
  writeFileSync(path.join(d, "git-guardian-ledger.jsonl"), v1("git-guardian", "gg.reset-hard"));
  chmodSync(path.join(d, "git-guardian-ledger.jsonl"), 0o000);
  rmSync(path.join(d, "heredoc-guard-ledger.jsonl"));
  mkdirSync(path.join(d, "heredoc-guard-ledger.jsonl"));
  writeFileSync(path.join(d, "human-confirm-gate-ledger.jsonl"), v1("human-confirm-gate", "hc.force"));
  const r = run("--dir", d);
  expect(r.status).toBe(0);
  expect(r.stdout).toContain("human-confirm-gate        hc.force      1\n");
  expect(r.stdout).toContain("incomplete: 3 of 6 ledgers missing or unavailable");
  expect(r.stdout).toContain(`block-dangerous-commands  unavailable: a link (${path.join(d, "block-dangerous-commands-ledger.jsonl")})`);
  expect(r.stdout).toContain(`git-guardian              unavailable: EACCES (${path.join(d, "git-guardian-ledger.jsonl")})`);
  expect(r.stdout).toContain(`heredoc-guard             unavailable: not a regular file (${path.join(d, "heredoc-guard-ledger.jsonl")})`);
  expect(r.stdout).not.toContain("bdc.browser");
  expect(run("--dir", d, "--total").stdout).toBe("1 incomplete\n");
});
