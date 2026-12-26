import { readFileSync } from "node:fs";
import { parseDocument } from "../lib/vendor/actions-yaml.generated.mjs";

const read = path => readFileSync(path, "utf8");
const { jobs } = parseDocument(read(".github/workflows/golem-powers-skill-tests.yml")).toJS();
const scripts = jobs["script-tests"];
const skills = jobs["python-skill-tests"];

// setup-python puts the last requested version on PATH. The skill runner
// uses the separate ratchet interpreter, which must resolve to that version.
function environment(steps) {
  const setup = steps.filter(s => s.uses?.startsWith("actions/setup-python@"));
  const installs = steps.filter(s => /\bpip\b/.test(s.run ?? ""));
  if (setup.length !== 2 || setup[0].with?.["update-environment"] === false ||
      setup[1].with?.["update-environment"] !== false ||
      setup[1].with?.["python-version-file"] !== "scripts/ratchet/python/.python-version" ||
      installs.length !== 2 || [...setup, ...installs].some(s => s.if || s["continue-on-error"])) return null;
  const version = setup[0].with?.["python-version"]?.trim().split(/\s+/).at(-1);
  if (version !== read("scripts/ratchet/python/.python-version").trim()) return null;
  return JSON.stringify([setup[0].uses, setup[1], installs.map(({name, ...step}) => step)]);
}

function coveredFiles() {
  const covered = new Set();
  const runner = skills.steps.findIndex(s => s.run === "scripts/ci/run-skill-tests.sh");
  const target = environment(skills.steps.slice(0, runner));
  if (runner < 0 || !target || scripts.if !== skills.if || scripts["continue-on-error"] ||
      scripts.env || skills.env || scripts.defaults || skills.defaults) return covered;
  const parts = scripts.strategy.matrix.include.map(row => row.part);
  for (const [i, step] of scripts.steps.entries()) {
    if (!parts.some(part => step.if === `matrix.part == '${part}'`) ||
        step["continue-on-error"] || step.env || step.shell || step["working-directory"]) continue;
    const lines = step.run?.trim().split("\n") ?? [];
    // Only unconditional simple commands. A selector, shell control flow or
    // an unfamiliar option anywhere in the block keeps it in the shards.
    if (!lines.length || !lines.every(line =>
      /^python -m pytest(?: (?:-q|scripts\/tests\/test_\w+\.py))+$/.test(line))) continue;
    if (environment(scripts.steps.slice(0, i)) !== target) continue;
    for (const line of lines) {
      for (const arg of line.split(" ")) if (arg.endsWith(".py")) covered.add(arg);
    }
  }
  return covered;
}

const covered = coveredFiles();
const counts = new Map();
for (const line of read(0).split("\n")) {
  const file = line.match(/^([^:]+\.py)::/)?.[1];
  if (file && !covered.has(file)) counts.set(file, (counts.get(file) ?? 0) + 1);
}
const [index, total] = process.argv.slice(2).map(Number);
const loads = Array(total).fill(0);
for (const [file, count] of [...counts].sort((a, b) => b[1] - a[1] || a[0].localeCompare(b[0]))) {
  const shard = loads.indexOf(Math.min(...loads));
  loads[shard] += count;
  if (shard === index) console.log(file);
}
