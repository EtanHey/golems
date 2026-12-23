import { expect, test } from "bun:test";
import { spawnSync } from "node:child_process";
import { mkdirSync, mkdtempSync, rmSync, writeFileSync } from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";
import { blockCommands, fillPlaceholders, shellBlocks } from "../guards/skill-recipes.mjs";

const repo = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "../..");
const script = path.join(repo, "scripts/guards/skill-recipes.mjs");
const fixtures = path.join(repo, "scripts/guards/fixtures/skill-recipes");
const run = (...args) => spawnSync(process.execPath, [script, ...args], { encoding: "utf8", timeout: 120000 });
const refusalsOf = out => JSON.parse(out).refusals.map(r => `${r.line} ${r.guard} ${r.allowed ? "allowed" : "counted"}`).sort();

test("splits a block into commands, joining continuations, compounds and heredocs", () => {
  const md = [
    "```bash",
    "# a comment",
    "echo one \\",
    "  two",
    "if true; then",
    "  echo in",
    "fi",
    "cat <<'EOF' > out.txt",
    "body",
    "EOF",
    "$ echo prompt",
    "```",
  ].join("\n");
  const [block] = shellBlocks(md);
  expect(blockCommands(block).map(c => [c.line, c.command])).toEqual([
    [3, "echo one \\\n  two"],
    [5, "if true; then\n  echo in\nfi"],
    [8, "cat <<'EOF' > out.txt\nbody\nEOF"],
    [11, "echo prompt"],
  ]);
});

test("fills placeholders but keeps real redirections", () => {
  expect(fillPlaceholders("ps -p <pid> -o pid= < in.txt > out.txt")).toBe("ps -p PLACEHOLDER -o pid= < in.txt > out.txt");
  expect(fillPlaceholders("bun x.mjs <transcript.jsonl|->")).toBe("bun x.mjs PLACEHOLDER");
});

test("the real guards refuse each planted bad recipe and pass the safe forms", () => {
  const result = run("--skills", path.join(fixtures, "planted"), "--allow", path.join(fixtures, "allow.json"), "--json");
  expect(result.status).toBe(0);
  // Line 16: the full-command-line process listing (secret-read-guard).
  // Line 17: a worktree beside the repo (tmp-block). Line 23: /tmp, allowed by the fixture list.
  expect(refusalsOf(result.stdout)).toEqual(["16 secret-read-guard counted", "17 tmp-block counted", "23 tmp-block allowed"]);
  const total = run("--skills", path.join(fixtures, "planted"), "--allow", path.join(fixtures, "allow.json"), "--total");
  expect(total.stdout.trim()).toBe("2");
}, 120000);

test("an allow entry that no longer matches fails the run", () => {
  const scratch = path.join(repo, "docs.local", "skill-recipes-tests");
  mkdirSync(scratch, { recursive: true });
  const dir = mkdtempSync(path.join(scratch, "stale-"));
  try {
    writeFileSync(path.join(dir, "SKILL.md"), "```bash\npgrep -f ok\n```\n");
    const allow = path.join(dir, "allow.json");
    writeFileSync(allow, JSON.stringify({ entries: [{ file: "SKILL.md", command: "pgrep -fl ok", guard: "secret-read-guard", reason: "x" }] }));
    const result = run("--skills", dir, "--allow", allow, "--total");
    expect(result.status).toBe(1);
    expect(result.stdout.trim()).toBe("0");
    expect(result.stderr).toContain("stale allow entry");
  } finally {
    rmSync(dir, { recursive: true, force: true });
  }
}, 120000);
