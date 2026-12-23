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

// Inside a git hook GIT_DIR points at the real repository, so the scratch ones drop the GIT_* variables.
const env = Object.fromEntries(Object.entries(process.env).filter(([key]) => !key.startsWith("GIT_")));

// Runs the real CLI on a scratch repository; `untracked` files are written but never added.
function lint(t, { files, debt = {}, untracked = {} }) {
  const root = mkdtempSync(join(tmpdir(), "skill-evals-"));
  t.after(() => rmSync(root, { recursive: true, force: true }));
  const write = (entries) => {
    for (const [file, text] of Object.entries(entries)) {
      mkdirSync(dirname(join(root, file)), { recursive: true });
      writeFileSync(join(root, file), text);
    }
  };
  const git = (...args) => assert.equal(spawnSync("git", ["-C", root, ...args], { env }).status, 0);
  write({ "scripts/ci/skill-evals-debt.json": JSON.stringify(debt), ...files });
  git("init", "-q");
  git("add", "-A");
  write(untracked);
  const run = spawnSync(process.execPath, [CHECKER, "--root", root], { encoding: "utf8", env });
  return { status: run.status, output: run.stdout + run.stderr };
}
const skill = (name, evals) => ({
  [`skills/golem-powers/${name}/SKILL.md`]: "# skill\n",
  ...(evals === undefined ? {} : { [`skills/golem-powers/${name}/evals/evals.json`]: evals }),
});

test("a skill with five usable cases passes", (t) => {
  const { status, output } = lint(t, { files: skill("good", suite(5)) });
  assert.equal(status, 0, output);
  assert.match(output, /1 skills checked, 0 still listed/);
});

for (const [name, files, expected] of [
  ["no evals file", skill("bad"), /bad\/evals\/evals\.json: 0 usable cases; a skill ships with at least 5/],
  ["four cases", skill("bad", suite(4)), /4 usable cases/],
  ["invalid JSON", skill("bad", "{"), /bad\/evals\/evals\.json: /],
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

test("only distinct cases with a task and a check count", () => {
  const cases = [
    { prompt: "a", assertions: ["x"] },
    { prompt: "a", assertions: ["copy"] },
    { prompt: " ", assertions: ["x"] },
    { prompt: "b", assertions: [] },
    { prompt: "c", assertions: [{ name: "" }] },
    { expected_output: "no task", assertions: ["x"] },
    null,
  ];
  assert.equal(countUsableCases(JSON.stringify(cases)), 1);
  for (const key of ["evals", "cases", "scenarios"]) assert.equal(countUsableCases(suite(3, key)), 3);
  assert.equal(countUsableCases('[{"given":"x","expect":{"loads":true}}]'), 1);
});

for (const [name, count, allowed, status, expected] of [
  ["holds at its listed count", 2, 2, 0, /1 still listed/],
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

test("a listed skill that no longer exists fails", (t) => {
  const { status, output } = lint(t, { files: skill("good", suite(5)), debt: { gone: 0 } });
  assert.equal(status, 1, output);
  assert.match(output, /gone is not a skill any more/);
});

test("an empty scan is an error, not a pass", (t) => {
  assert.equal(lint(t, { files: { "README.md": "x\n" } }).status, 2);
});

test("the required Script job runs the check and nothing can swallow its failure", () => {
  const workflow = readFileSync(new URL("../../.github/workflows/golem-powers-skill-tests.yml", import.meta.url), "utf8");
  const job = workflow.split("\n  script-tests:\n")[1].split(/\n  [a-z-]+:\n/)[0];
  assert.match(job, /name: Script test suites \(bun, node, sh\)\n/);
  assert.doesNotMatch(job, /continue-on-error/);
  const step = job.split("\n      - ").find((part) => part.startsWith("name: Check every skill ships evals\n"));
  assert.ok(step, "step missing");
  assert.deepEqual(step.trimEnd().split("\n").slice(1).map((line) => line.trim()), [
    "run: |",
    "node --test scripts/tests/check-skill-evals.test.mjs",
    "node scripts/ci/check-skill-evals.mjs",
  ]);
});
