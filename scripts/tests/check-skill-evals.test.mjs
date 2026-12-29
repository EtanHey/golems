import assert from "node:assert/strict";
import { spawnSync } from "node:child_process";
import { mkdirSync, mkdtempSync, readFileSync, rmSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { dirname, join } from "node:path";
import { test } from "node:test";
import { fileURLToPath } from "node:url";
import { countUsableCases } from "../ci/check-skill-evals.mjs";

const CHECKER = fileURLToPath(new URL("../ci/check-skill-evals.mjs", import.meta.url));
const suite = (n, key = "evals") =>
  JSON.stringify({ [key]: Array.from({ length: n }, (_, i) => ({ prompt: `task ${i}`, assertions: ["checked"] })) });

// A small explicit environment: no GIT_* from a calling hook, no user or system git config.
const env = {
  PATH: process.env.PATH ?? "/usr/bin:/bin",
  HOME: tmpdir(),
  GIT_CONFIG_NOSYSTEM: "1",
  GIT_CONFIG_GLOBAL: "/dev/null",
  GIT_AUTHOR_NAME: "t",
  GIT_AUTHOR_EMAIL: "t@example.invalid",
  GIT_COMMITTER_NAME: "t",
  GIT_COMMITTER_EMAIL: "t@example.invalid",
};

// Runs the real CLI on a scratch repository; `untracked` files are written but never added.
// With `baseDebt` a first commit carries that debt list (or none, for null) and its SHA is passed as --base.
function lint(t, { files, debt = {}, untracked = {}, args = [], baseDebt, baseFiles = {}, removed = [] }) {
  const root = mkdtempSync(join(tmpdir(), "skill-evals-"));
  t.after(() => rmSync(root, { recursive: true, force: true }));
  const write = (entries) => {
    for (const [file, text] of Object.entries(entries)) {
      mkdirSync(dirname(join(root, file)), { recursive: true });
      writeFileSync(join(root, file), text);
    }
  };
  const git = (...args) => {
    const run = spawnSync("git", ["-C", root, ...args], { env, encoding: "utf8" });
    assert.equal(run.status, 0, run.stderr);
    return run.stdout.trim();
  };
  git("init", "-q");
  if (baseDebt !== undefined) {
    write({ "README.md": "base\n", ...baseFiles });
    if (baseDebt !== null) write({ "scripts/ci/skill-evals-debt.json": JSON.stringify(baseDebt) });
    git("add", "-A");
    git("commit", "-q", "-m", "base");
    args = [...args, "--base", git("rev-parse", "HEAD")];
    if (removed.length) git("rm", "-q", "-r", "--", ...removed);
  }
  write({ "scripts/ci/skill-evals-debt.json": JSON.stringify(debt), ...files });
  git("add", "-A");
  write(untracked);
  const run = spawnSync(process.execPath, [CHECKER, "--root", root, ...args], { encoding: "utf8", env });
  return { status: run.status, output: run.stdout + run.stderr };
}
const skill = (name, evals) => ({
  [`skills/golem-powers/${name}/SKILL.md`]: "# skill\n",
  ...(evals === undefined ? {} : { [`skills/golem-powers/${name}/evals/evals.json`]: evals }),
});

test("a skill with five usable cases passes", (t) => {
  const { status, output } = lint(t, { files: skill("good", suite(5)) });
  assert.equal(status, 0, output);
  assert.match(output, /1 skills scanned, no new gaps; 0 known short skills remain/);
});

for (const [name, files, expected] of [
  ["no evals file", skill("bad"), /bad\/evals\/evals\.json: 0 usable cases; a skill ships with at least 5/],
  ["four cases", skill("bad", suite(4)), /4 usable cases/],
  ["invalid JSON", skill("bad", "{"), /bad\/evals\/evals\.json: /],
  ["an empty file", skill("bad", ""), /bad\/evals\/evals\.json: /],
  ["no case list", skill("bad", '{"note":"todo"}'), /no case list/],
  ["a suite under another filename", { ...skill("bad"), "skills/golem-powers/bad/evals/cases.json": suite(5) }, /0 usable cases/],
]) {
  test(`a skill with ${name} fails`, (t) => {
    const { status, output } = lint(t, { files: { ...skill("good", suite(5)), ...files } });
    assert.equal(status, 1, output);
    assert.match(output, expected);
    assert.doesNotMatch(output, /good/);
  });
}

test("an untracked suite does not count", (t) => {
  const { status, output } = lint(t, {
    files: skill("bad"),
    untracked: { "skills/golem-powers/bad/evals/evals.json": suite(5) },
  });
  assert.equal(status, 1, output);
});

test("near misses stay clear: helper folders, nested editions and other libraries", (t) => {
  const { status, output } = lint(t, {
    files: {
      ...skill("good", suite(5)),
      "skills/golem-powers/_shared/README.md": "shared\n",
      "skills/golem-powers/hook-only/hook.py": "pass\n",
      "skills/golem-powers/good/editions/lite/SKILL.md": "# edition\n",
      "skills/vendor/other/SKILL.md": "# vendored\n",
    },
  });
  assert.equal(status, 0, output);
});

const five = (item) => JSON.stringify(Array.from({ length: 5 }, (_, i) => item(i)));

for (const [name, item] of [
  ["assertions is a boolean", (i) => ({ prompt: `task ${i}`, assertions: false })],
  ["assertions is a number", (i) => ({ prompt: `task ${i}`, assertions: 3 })],
  ["assertions is text, not a list", (i) => ({ prompt: `task ${i}`, assertions: "works" })],
  ["assertions holds null and false", (i) => ({ prompt: `task ${i}`, assertions: [null, false] })],
  ["one assertion of two is empty", (i) => ({ prompt: `task ${i}`, assertions: ["works", null] })],
  ["assertions only have names", (i) => ({ prompt: `task ${i}`, assertions: [{ name: "works", type: "content" }] })],
  ["assertions are blank", (i) => ({ prompt: `task ${i}`, assertions: [{ text: " " }] })],
  ["expect is a bare boolean", (i) => ({ prompt: `task ${i}`, expect: true })],
  ["expect names nothing", (i) => ({ prompt: `task ${i}`, expect: [false] })],
  ["expect has only null", (i) => ({ prompt: `task ${i}`, expect: { result: null } })],
  ["the prompt is a number", (i) => ({ prompt: i, assertions: ["works"] })],
  ["the input has no text", (i) => ({ input: { flag: true, row: i }, assertions: ["works"] })],
  ["there is no task", (i) => ({ expected_output: `out ${i}`, assertions: ["works"] })],
  ["the rows are null", () => null],
  ["the task is a copy", () => ({ prompt: "same", assertions: ["works"] })],
]) {
  test(`five rows fail when ${name}`, (t) => {
    const { status, output } = lint(t, { files: skill("bad", five(item)) });
    assert.equal(status, 1, output);
    assert.match(output, /bad\/evals\/evals\.json: [01] usable cases/);
  });
}

for (const [name, item] of [
  ["text assertions", (i) => ({ prompt: `task ${i}`, assertions: ["works"] })],
  ["described assertions", (i) => ({ given: `task ${i}`, assertions: [{ name: "a", description: "works" }] })],
  ["claims", (i) => ({ prompt: `task ${i}`, assertions: [{ id: "a", claim: "works" }] })],
  ["a structured input", (i) => ({ input: { script: "run.py", args: [`${i}`] }, assertions: [{ text: "works" }] })],
  ["expected behaviors", (i) => ({ prompt: `task ${i}`, expected_behaviors: [{ description: "works" }] })],
  ["a named false expectation", (i) => ({ prompt: `task ${i}`, expect: { no_skill: false } })],
]) {
  test(`five rows pass with ${name}`, (t) => {
    const { status, output } = lint(t, { files: skill("good", five(item)) });
    assert.equal(status, 0, output);
  });
}

test("a copied structured task with its keys in another order counts once", () => {
  const rows = [0, 1, 2, 3].map((i) => ({ input: { script: "run.py", args: [`${i}`] }, assertions: ["works"] }));
  rows.push({ input: { args: ["0"], script: "run.py" }, assertions: ["works"] });
  assert.equal(countUsableCases(JSON.stringify(rows)), 4);
  // Array order still matters: the same arguments in another order are another task.
  rows.push({ input: { script: "run.py", args: ["b", "a"] }, assertions: ["works"] });
  rows.push({ input: { script: "run.py", args: ["a", "b"] }, assertions: ["works"] });
  assert.equal(countUsableCases(JSON.stringify(rows)), 6);
});

test("cases are found under every list name the suites use", () => {
  for (const key of ["evals", "cases", "scenarios"]) assert.equal(countUsableCases(suite(3, key)), 3);
});

for (const [name, target, status, expected] of [
  ["a valid target passes despite unrelated debt", "good", 0, /good ships 5 usable cases/],
  ["a target listed at zero", "listed", 1, /listed\/evals\/evals\.json is not tracked/],
  ["a target listed short", "short", 1, /short\/evals\/evals\.json: 2 usable cases; a skill ships with at least 5/],
  ["a target with an untracked suite", "listed-draft", 1, /listed-draft\/evals\/evals\.json is not tracked/],
  ["an untracked target", "draft", 1, /draft\/SKILL\.md is not tracked/],
  ["an unknown target", "missing", 1, /missing\/SKILL\.md is not tracked/],
  ["a path", "skills/golem-powers/good", 2, /is not a skill name/],
  ["a parent path", "../good", 2, /is not a skill name/],
  ["an empty name", "", 2, /is not a skill name/],
]) {
  test(`--skill: ${name}`, (t) => {
    const result = lint(t, {
      files: { ...skill("good", suite(5)), ...skill("listed"), ...skill("listed-draft"), ...skill("short", suite(2)) },
      debt: { listed: 0, "listed-draft": 0, short: 2 },
      untracked: { ...skill("draft", suite(5)), "skills/golem-powers/listed-draft/evals/evals.json": suite(5) },
      args: ["--skill", target],
    });
    assert.equal(result.status, status, result.output);
    assert.match(result.output, expected);
  });
}

for (const args of [["--skill"], ["--strict", "good"], ["good"], ["--skill", "good", "--base", "HEAD"]]) {
  test(`bad arguments are refused: ${args.join(" ")}`, (t) => {
    const { status, output } = lint(t, { files: skill("good", suite(5)), args });
    assert.equal(status, 2, output);
    assert.match(output, /usage: check-skill-evals\.mjs/);
  });
}

for (const [name, count, allowed, status, expected] of [
  ["holds at its listed count", 2, 2, 0, /1 known short skills remain/],
  ["may not lose cases", 1, 2, 1, /down from 2; restore them/],
  ["must update its entry after gaining cases", 3, 2, 1, /set it to 3/],
  ["must leave the list at the minimum", 5, 2, 1, /remove it/],
  ["cannot be listed at the minimum", 5, 5, 1, /whole number from 0 to 4/],
]) {
  test(`a listed skill ${name}`, (t) => {
    const result = lint(t, { files: skill("short", suite(count)), debt: { short: allowed } });
    assert.equal(result.status, status, result.output);
    assert.match(result.output, expected);
  });
}

for (const [name, baseDebt, debt, count, status, expected] of [
  ["a new short skill cannot be added to the list", { old: 1 }, { old: 1, fresh: 0 }, 0, 1, /fresh is new in the list/],
  ["a listed count cannot be lowered with its cases", { old: 3 }, { old: 1 }, 1, 1, /old is listed as 1, down from 3/],
  ["an unchanged list passes", { old: 1 }, { old: 1 }, 1, 0, /1 known short skills remain/],
  ["a raised count passes", { old: 1 }, { old: 2 }, 2, 0, /1 known short skills remain/],
  ["a base without the list yet passes", null, { old: 1 }, 1, 0, /1 known short skills remain/],
]) {
  test(`--base: ${name}`, (t) => {
    const files = { ...skill("old", suite(count)), ...("fresh" in debt ? skill("fresh") : {}) };
    const result = lint(t, { files, debt, baseDebt, baseFiles: skill("old") });
    assert.equal(result.status, status, result.output);
    assert.match(result.output, expected);
  });
}

test("--base without a list yet: a skill new in the pull request cannot be listed", (t) => {
  const files = { ...skill("old", suite(1)), ...skill("fresh") };
  const result = lint(t, { files, debt: { old: 1, fresh: 0 }, baseDebt: null, baseFiles: skill("old") });
  assert.equal(result.status, 1, result.output);
  assert.match(result.output, /fresh is new in the list/);
  assert.doesNotMatch(result.output, /old is new/);
});

// SKILL.md text long enough for git to pair an identical copy as a rename and to tell another one apart.
const body = (words) => `# ${words}\n\n${Array.from({ length: 12 }, (_, i) => `${words} line ${i}`).join("\n")}\n`;
const moveBase = (count) => ({
  [`skills/golem-powers/eli5/SKILL.md`]: body("explain simply"),
  [`skills/golem-powers/eli5/evals/evals.json`]: suite(count),
});
const movedTo = (name, text, count) => ({
  [`skills/golem-powers/${name}/SKILL.md`]: text,
  [`skills/golem-powers/${name}/evals/evals.json`]: suite(count),
});

for (const [name, files, debt, status, expected] of [
  ["a pure rename keeps its entry", movedTo("eli6", body("explain simply"), 2), { eli6: 2 }, 0, /1 known short skills remain/],
  ["a rename may raise its entry", movedTo("eli6", body("explain simply"), 3), { eli6: 3 }, 0, /1 known short skills remain/],
  ["a rename must drop the old entry", movedTo("eli6", body("explain simply"), 2), { eli5: 2, eli6: 2 }, 1, /eli5 is not a skill any more/],
  ["a rename may not lower its entry",movedTo("eli6", body("explain simply"), 1), { eli6: 1 }, 1, /eli6 is listed as 1, down from 2/],
  ["deleting one skill and adding another gives no credit", movedTo("other", body("route the fleet"), 2), { other: 2 }, 1, /other is new in the list/],
]) {
  test(`--base: ${name}`, (t) => {
    const result = lint(t, {
      files, debt, baseDebt: { eli5: 2 }, baseFiles: moveBase(2), removed: ["skills/golem-powers/eli5"],
    });
    assert.equal(result.status, status, result.output);
    assert.match(result.output, expected);
  });
}

test("--base: one old name gives credit to one new name only", (t) => {
  const files = { ...movedTo("eli6", body("explain simply"), 2), ...movedTo("eli7", body("explain simply"), 2) };
  const result = lint(t, {
    files, debt: { eli6: 2, eli7: 2 }, baseDebt: { eli5: 2 }, baseFiles: moveBase(2), removed: ["skills/golem-powers/eli5"],
  });
  assert.equal(result.status, 1, result.output);
  assert.match(result.output, /eli[67] is new in the list/);
});

test("a listed skill that no longer exists fails", (t) => {
  const { status, output } = lint(t, { files: skill("good", suite(5)), debt: { gone: 0 } });
  assert.equal(status, 1, output);
  assert.match(output, /gone is not a skill any more/);
});

test("an empty scan is an error, not a pass", (t) => {
  assert.equal(lint(t, { files: { "README.md": "x\n" } }).status, 2);
});

test("the Script job runs the check on ready pull requests and nothing can swallow its failure", () => {
  const workflow = readFileSync(new URL("../../.github/workflows/golem-powers-skill-tests.yml", import.meta.url), "utf8");
  assert.match(workflow.split("\njobs:\n")[0], /pull_request:\n\s+types: \[opened, synchronize, reopened, ready_for_review\]\n/);
  const job = workflow.split("\n  script-tests:\n")[1].split(/\n  [a-z-]+:\n/)[0];
  assert.match(job, /^    if: github\.event_name != 'pull_request' \|\| github\.event\.pull_request\.draft == false\n/);
  assert.match(job, /^          - \{ part: node, row: node, depth: 1 \}$/m);
  assert.doesNotMatch(job, /continue-on-error/);
  // The required check is the closing job; it is green only when the node part succeeded.
  const closing = workflow.split("\n  script-tests-green:\n")[1].split(/\n  [a-z-]+:\n/)[0];
  assert.match(closing, /name: Script test suites \(bun, node, sh\)\n    needs: \[script-tests\]\n/);
  assert.match(closing, /run: python3 scripts\/ci\/parts-green\.py script-tests=node,/);
  assert.doesNotMatch(closing, /continue-on-error/);
  const step = job.split("\n      - ").find((part) => part.startsWith("name: Check every skill ships evals\n"));
  assert.ok(step, "step missing");
  assert.deepEqual(step.trimEnd().split("\n").slice(1).map((line) => line.trim()).filter((line) => !line.startsWith("#")), [
    "if: matrix.part == 'node'",
    "env:",
    "BASE_SHA: ${{ github.event.pull_request.base.sha }}",
    "run: |",
    "node --test scripts/tests/check-skill-evals.test.mjs",
    'if [ -n "$BASE_SHA" ]; then',
    'git fetch --no-tags --depth=1 origin "$BASE_SHA"',
    'node scripts/ci/check-skill-evals.mjs --base "$BASE_SHA"',
    "else",
    "node scripts/ci/check-skill-evals.mjs",
    "fi",
  ]);
});
