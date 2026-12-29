import { afterAll, expect, test } from "bun:test";
import { spawnSync } from "node:child_process";
import { mkdirSync, mkdtempSync, rmSync, writeFileSync } from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";

const repo = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "../..");
// SKILL_RECIPES_SCRIPT points the suite at another copy of the script, so the
// same tests can be shown failing on an older revision.
const script = process.env.SKILL_RECIPES_SCRIPT ?? path.join(repo, "scripts/guards/skill-recipes.mjs");
const { blockCommands, fillPlaceholders, shellBlocks, verdict } = await import(script);
const fixtures = path.join(repo, "scripts/guards/fixtures/skill-recipes");
const scratch = path.join(repo, "docs.local", "skill-recipes-tests");
mkdirSync(scratch, { recursive: true });
const dirs = [];
afterAll(() => dirs.forEach(d => rmSync(d, { recursive: true, force: true })));
const tempDir = prefix => { const d = mkdtempSync(path.join(scratch, prefix)); dirs.push(d); return d; };
const run = (...args) => spawnSync(process.execPath, [script, "--tree", repo, ...args], { encoding: "utf8", timeout: 120000 });
const refusalsOf = out => JSON.parse(out).refusals.map(r => `${r.line} ${r.guard} ${r.allowed ? "allowed" : "counted"}`).sort();
const commandsOf = md => shellBlocks(md).flatMap(b => blockCommands(b).map(c => c.command));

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

test("a final do argument leaves the next command on its own line", () => {
  const [block] = shellBlocks("```bash\necho do\npwd\n```");
  expect(blockCommands(block).map(c => [c.line, c.command])).toEqual([[2, "echo do"], [3, "pwd"]]);
});

test("then and else arguments do not join recipes but compound commands stay together", () => {
  const loop = "for x in a b; do\n  echo \"$x\"\ndone";
  const branch = "if true; then\n  echo yes\nelse\n  echo no\nfi";
  const lines = ["printf then", "echo else # advice", "echo to-do", "echo do do", loop, branch, "pwd"];
  expect(commandsOf(["```sh", ...lines, "```"].join("\n"))).toEqual(lines);
});

test("a loop following a shell operator stays together through done", () => {
  const loop = "true && for x in a b; do\n  echo \"$x\"\ndone";
  expect(commandsOf(["```bash", loop, "pwd", "```"].join("\n"))).toEqual([loop, "pwd"]);
});

test("a here-string leaves the next recipe on its own line", () => {
  const [block] = shellBlocks("```bash\ncat <<< sample\necho next\n```");
  expect(blockCommands(block).map(c => [c.line, c.command])).toEqual([
    [2, "cat <<< sample"],
    [3, "echo next"],
  ]);
});

test("a here-string still scans quotes and a following heredoc", () => {
  const [block] = shellBlocks("```bash\ncat <<<word; cat <<END\nbody\nEND\ncat <<<'two\nlines'\nls\n```");
  expect(blockCommands(block).map(c => [c.line, c.command])).toEqual([
    [2, "cat <<<word; cat <<END\nbody\nEND"],
    [5, "cat <<<'two\nlines'"],
    [7, "ls"],
  ]);
});

// C2: fences as Markdown reads them.
test("a shell fence inside a blockquote counts", () => {
  expect(commandsOf("> Run:\n>\n> ```bash\n> pgrep -fl x\n> ```\n")).toEqual(["pgrep -fl x"]);
});

test("a shell fence shown inside a longer fence is not a shell block", () => {
  const md = ["````text", "```bash", "pgrep -fl shown-only", "```", "````", "```bash", "echo real", "```"].join("\n");
  expect(commandsOf(md)).toEqual(["echo real"]);
});

test("a quoted text fence ends when the quote ends, so a real bash block after it counts", () => {
  const md = ["> ```text", "> shown only", "", "```bash", "echo real", "```"].join("\n");
  expect(commandsOf(md)).toEqual(["echo real"]);
});

test("a quoted shell fence ends when the quote ends and keeps its own lines", () => {
  const md = ["> ```bash", "> pgrep -f a", "plain text", "```bash", "echo b", "```"].join("\n");
  expect(shellBlocks(md).map(b => blockCommands(b).map(c => c.command))).toEqual([["pgrep -f a"], ["echo b"]]);
});

test("a body line starting with > in an unquoted shell block stays code", () => {
  const md = ["```bash", "cat <<EOF > note.txt", "> quoted line", "EOF", "```"].join("\n");
  expect(commandsOf(md)).toEqual(["cat <<EOF > note.txt\n> quoted line\nEOF"]);
});

// Only a plain-object answer with known decision values can be an allow.
test("an exit-0 answer that is not a plain object or has an unknown decision is a hook error", () => {
  expect(verdict(0, "{}").verdict).toBe("allowed");
  for (const body of ["[]", "5", '{"decision":"approve"}', '{"hookSpecificOutput":{"permissionDecision":"allow"}}',
    '{"hookSpecificOutput":"deny"}', '{"hookSpecificOutput":[]}']) {
    expect([body, verdict(0, body).verdict]).toEqual([body, "error"]);
  }
  expect(verdict(0, '{"decision":"block","reason":"r"}').verdict).toBe("refused");
  expect(verdict(2, "[]").verdict).toBe("refused");
});

// C3: heredoc bodies are data; comments are not code.
test("an apostrophe in heredoc data does not swallow the next command", () => {
  const md = ["```bash", "cat <<'EOF' > note.txt", "don't stop", "EOF", "echo next", "```"].join("\n");
  expect(commandsOf(md)).toEqual(["cat <<'EOF' > note.txt\ndon't stop\nEOF", "echo next"]);
});

test("a pipeline with an inline comment stays one command", () => {
  const md = ["```bash", "ls |   # list first", "  wc -l", "echo next", "```"].join("\n");
  expect(commandsOf(md)).toEqual(["ls |   # list first\n  wc -l", "echo next"]);
});

// C4: placeholders outside quotes only.
test("fills placeholders outside quotes and keeps quoted text and real redirections", () => {
  expect(fillPlaceholders("ps -p <pid> -o pid= < in.txt > out.txt")).toBe("ps -p PLACEHOLDER -o pid= < in.txt > out.txt");
  expect(fillPlaceholders("bun x.mjs <transcript.jsonl|->")).toBe("bun x.mjs PLACEHOLDER");
  expect(fillPlaceholders(`echo "<name>" '<other>' <pid>`)).toBe(`echo "<name>" '<other>' PLACEHOLDER`);
});

// C1: a broken guard never looks like an allowing one.
const PROBE_ANSWERS = `
import json, sys
command = json.load(sys.stdin)["tool_input"]["command"]
if MODE != "silent":
    if any(k in command for k in ("skill-recipes-probe", "reset --hard")):
        print(json.dumps({"decision": "block", "reason": "probe"})); sys.exit(2)
    if command in ("ls", "git status"):
        print("{}"); sys.exit(0)
if MODE == "crash":
    sys.exit(1)
if MODE == "advisory":
    print(json.dumps({"hookSpecificOutput": {"hookEventName": "PreToolUse",
        "additionalContext": "TMP-BLOCK advisory: hook error (ValueError: x); this call is allowed"}})); sys.exit(0)
sys.exit(0)
`;
const HOOKS = [
  "skills/golem-powers/secret-read-guard/hooks/secret-read-guard-pretooluse.py",
  "skills/golem-powers/tmp-block/hooks/tmp-block-pretooluse.py",
  "skills/golem-powers/git-guardian/hooks/pre_tool_use.py",
  "skills/golem-powers/human-confirm-gate/hooks/human-confirm-pretooluse.py",
];
function brokenTree(mode) {
  const tree = tempDir(`tree-${mode}-`);
  for (const hook of HOOKS) {
    mkdirSync(path.dirname(path.join(tree, hook)), { recursive: true });
    writeFileSync(path.join(tree, hook), `MODE = ${JSON.stringify(mode)}\n${PROBE_ANSWERS}`);
  }
  const skills = path.join(tree, "skills-under-test");
  mkdirSync(skills);
  writeFileSync(path.join(skills, "SKILL.md"), "```bash\necho hi\n```\n");
  const allow = path.join(tree, "allow.json");
  writeFileSync(allow, JSON.stringify({ entries: [{ file: "SKILL.md", command: "echo hi", guard: "tmp-block", reason: "x" }] }));
  return { tree, skills, allow };
}
const runIn = ({ tree, skills, allow }) =>
  spawnSync(process.execPath, [script, "--tree", tree, "--skills", skills, "--allow", allow, "--total"], { encoding: "utf8", timeout: 120000 });

test("a guard that answers nothing fails its self-check and the run", () => {
  const result = runIn(brokenTree("silent"));
  expect(result.status).toBe(2);
  expect(result.stderr).toContain("self-check failed");
}, 120000);

for (const mode of ["crash", "advisory"]) {
  test(`a hook ${mode} during the run fails it, even with a matching allow entry`, () => {
    const result = runIn(brokenTree(mode));
    expect(result.status).toBe(2);
    expect(result.stderr).toContain("hook error");
  }, 120000);
}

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
  const dir = tempDir("stale-");
  writeFileSync(path.join(dir, "SKILL.md"), "```bash\npgrep -f ok\n```\n");
  const allow = path.join(dir, "allow.json");
  writeFileSync(allow, JSON.stringify({ entries: [{ file: "SKILL.md", command: "pgrep -fl ok", guard: "secret-read-guard", reason: "x" }] }));
  const result = run("--skills", dir, "--allow", allow, "--total");
  expect(result.status).toBe(1);
  expect(result.stdout.trim()).toBe("0");
  expect(result.stderr).toContain("stale allow entry");
}, 120000);
