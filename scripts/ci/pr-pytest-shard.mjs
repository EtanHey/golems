import { readFileSync } from "node:fs";
import { parseDocument } from "../lib/vendor/actions-yaml.generated.mjs";

const read = path => readFileSync(path, "utf8");
const { jobs } = parseDocument(read(".github/workflows/golem-powers-skill-tests.yml")).toJS();
const scripts = jobs["script-tests"];
const skills = jobs["python-skill-tests"];

// setup-python puts the last requested version on PATH. The skill runner
// uses the separate ratchet interpreter, which must resolve to that version.
function environment(job, rows, steps) {
  if (!rows.length || job.env || job.defaults || job.services || job.container) return null;
  const images = rows.map(row => job["runs-on"] === "${{ matrix.image }}" ? row.image : job["runs-on"]);
  const image = images[0];
  if (typeof image !== "string" || !/^ubuntu-[\w.-]+$/.test(image) ||
      images.some(value => value !== image)) return null;
  const checkouts = steps.filter(s => s.uses?.startsWith("actions/checkout@"));
  if (checkouts.length !== 1) return null;
  const checkout = checkouts[0];
  const depth = checkout.with?.["fetch-depth"];
  if (!rows.every(row => (depth === "${{ matrix.depth }}" ? row.depth : depth) === 0)) return null;
  // Compare the full install command, including every package. Unknown
  // forms and extra apt steps leave all files in the skill shards.
  const tools = steps.filter(s => /\bapt\b/.test(s.run ?? ""));
  const prefix = 'sudo CI_APT_ARCHIVES_DIR="${{ runner.temp }}/apt-archives" bash scripts/ci/apt-install.sh ';
  if (tools.length !== 1 || !tools[0].run.startsWith(prefix) ||
      !/^[\w.+-]+( [\w.+-]+)*$/.test(tools[0].run.slice(prefix.length))) return null;
  const { name, if: condition, ...apt } = tools[0];
  if (condition !== (job === scripts ? "matrix.part == 'python-1' || matrix.part == 'python-2'" : undefined)) return null;
  const runtimes = steps.filter(s => /^(actions\/setup-node|oven-sh\/setup-bun)@/.test(s.uses));
  const setup = steps.filter(s => s.uses?.startsWith("actions/setup-python@"));
  const installs = steps.filter(s => /\bpip\b/.test(s.run ?? ""));
  if (setup.length !== 2 || setup[0].with?.["update-environment"] === false ||
      setup[1].with?.["update-environment"] !== false ||
      setup[1].with?.["python-version-file"] !== "scripts/ratchet/python/.python-version" ||
      installs.length !== 2 || runtimes.length !== 2 ||
      [checkout, apt, ...runtimes, ...setup, ...installs].some(s => "if" in s || s["continue-on-error"]) ||
      steps.some(s => !installs.includes(s) && /GITHUB_(ENV|PATH)|git fetch/.test(s.run ?? ""))) return null;
  const versions = setup[0].with?.["python-version"];
  if (typeof versions !== "string") return null;
  const version = versions.trim().split(/\s+/).at(-1);
  if (version !== read("scripts/ratchet/python/.python-version").trim()) return null;
  return JSON.stringify([image, {...checkout, with: {...checkout.with, "fetch-depth": 0}},
    apt, runtimes, {...setup[0], with: {...setup[0].with, "python-version": version}},
    setup[1], installs.map(({name, ...step}) => step)]);
}

function matrixRows(job) {
  const matrix = job.strategy?.matrix;
  return matrix && Object.keys(matrix).length === 1 && Array.isArray(matrix.include) &&
    matrix.include.every(row => typeof row?.part === "string")
    ? matrix.include : [];
}

function coveredFiles() {
  const covered = new Set();
  const runner = skills.steps.findIndex(s => s.run === "scripts/ci/run-skill-tests.sh");
  const target = environment(skills, matrixRows(skills).filter(row => row.part === "skills"),
    skills.steps.slice(0, runner));
  if (runner < 0 || !target || scripts.if !== skills.if || scripts["continue-on-error"]) return covered;
  const run = skills.steps[runner];
  if (run.shell || run["working-directory"] ||
      Object.entries(run.env ?? {}).some(([key, value]) => key !== "RUN_SKILL_TESTS_SHARD" &&
        !(key === "RUN_SKILL_TESTS_PR" && value === "${{ github.event_name == 'pull_request' }}"))) return covered;
  const rows = matrixRows(scripts).filter(row => ["python-1", "python-2"].includes(row.part));
  const parts = rows.map(row => row.part);
  for (const [i, step] of scripts.steps.entries()) {
    if (!parts.some(part => step.if === `matrix.part == '${part}'`) ||
        step["continue-on-error"] || step.env || step.shell || step["working-directory"]) continue;
    const part = step.run?.match(/^node scripts\/ci\/run-lanes\.mjs scripts\/ci\/python-suites-([12])\.json$/)?.[1];
    if (!part || step.if !== `matrix.part == 'python-${part}'`) continue;
    const prior = scripts.steps.slice(0, i).filter(s => s.if !== "matrix.part == 'bun' || matrix.part == 'node'");
    if (environment(scripts, rows, prior) !== target) continue;
    // Only an unconditional, whole-file pytest invocation owns collected cases.
    const { units } = JSON.parse(read(`scripts/ci/python-suites-${part}.json`));
    for (const { command } of units) {
      if (command.length !== 5 || command[0] !== "python" || command[1] !== "-m" ||
          command[2] !== "pytest" || !command.slice(3).includes("-q")) continue;
      const file = command[3] === "-q" ? command[4] : command[3];
      if (/^scripts\/tests\/test_\w+\.py$/.test(file)) covered.add(file);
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
const [index, total] = process.argv.slice(2, 4).map(Number);
const { files, perCase } = JSON.parse(read("scripts/ci/skill-test-seconds.json"));
// Discovery owns membership. Stale timing rows cannot add files to a shard.
const units = [...counts].map(([file, count]) => [file, files[file] ?? count * perCase]);
const evals = new Set(process.argv.slice(4));
for (const suite of evals) units.push([suite, files[suite] ?? perCase]);
const loads = Array(total).fill(0);
for (const [file, seconds] of units.sort((a, b) => b[1] - a[1] || a[0].localeCompare(b[0]))) {
  const shard = loads.indexOf(Math.min(...loads));
  loads[shard] += seconds;
  if (shard === index) console.log(evals.has(file) ? "eval:" + file : file);
}
