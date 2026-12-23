// Runs scripts/weave_workflow.js with stubbed agent()/parallel()/phase()/log().
// usage: node workflow_harness.mjs <script> <scenario.json>
// Loop helpers are faithful: the stub runs the exact bash lines from the helper's prompt and
// returns what a helper would. Readers follow the scenario: rows to write per target, then all
// four miner files; `die` writes nothing, `partial` writes the findings file only, then dies.
// Prints one JSON line: {result, error, calls: [{label, model, effort}], maxInFlight, reads}.
import { readFileSync, writeFileSync } from "node:fs";
import { spawnSync } from "node:child_process";

const [scriptPath, scenarioPath] = process.argv.slice(2);
const scenario = JSON.parse(readFileSync(scenarioPath, "utf8"));
const source = readFileSync(scriptPath, "utf8").replace(/^export const meta =/m, "const meta =");
const AsyncFunction = Object.getPrototypeOf(async () => {}).constructor;
const body = new AsyncFunction("agent", "parallel", "pipeline", "phase", "log", "args", "budget", source);

const calls = [], reads = {}, logs = [], items = [];
let inFlight = 0, maxInFlight = 0;

function runHelper(prompt) {
  const block = prompt.split("```bash\n")[1].split("\n```")[0].split("\n");
  let exit_code = 0, stderr_tail = "", last = "";
  block.forEach((line, i) => {
    const run = spawnSync("bash", ["-c", line], { encoding: "utf8" });
    if (i === 0 && block.length > 1) {
      exit_code = run.status;
      stderr_tail = run.stderr.split("\n").slice(-20).join("\n");
    }
    last = run.stdout;
  });
  return { exit_code, stderr_tail, ...JSON.parse(last) };
}

function runReader(prompt) {
  const item = JSON.parse(prompt.split("\nITEM:\n")[1]);
  items.push(item);
  const seen = (reads[item.key] = (reads[item.key] ?? 0) + 1);
  const name = item.kind === "mine" || item.kind === "widen" ? item.target : item.kind;
  const dies = (spec) => spec === "always" || seen <= (spec ?? 0);
  if (dies(scenario.die?.[name])) return null; // died before writing anything
  readFileSync(item.session.ctx, "utf8"); // a reader opens the context it is given; a missing path throws
  const rows = scenario.rows?.[`${item.kind}:${item.target}`] ?? scenario.rows?.[item.kind] ?? [];
  writeFileSync(item.out, rows.map((row) => JSON.stringify(row) + "\n").join(""));
  if (dies(scenario.partial?.[name])) return null; // died after the findings file only
  const session = item.session?.label ?? item.target;
  writeFileSync(item.answers, JSON.stringify({ A1: "NO-EVIDENCE" }));
  writeFileSync(item.denominator, JSON.stringify({ session, model: "stub-model", user_messages: 3 }));
  writeFileSync(item.children, "[]");
  return `WEAVE_MINE_DONE ${item.key} ${rows.length}`;
}

async function agent(prompt, opts = {}) {
  calls.push({ label: opts.label, model: opts.model ?? null, effort: opts.effort ?? null, schema: opts.schema !== undefined });
  inFlight++;
  maxInFlight = Math.max(maxInFlight, inFlight);
  try {
    await new Promise((resolve) => setTimeout(resolve, 5)); // let siblings overlap
    return opts.label.startsWith("loop:") ? runHelper(prompt) : runReader(prompt);
  } finally {
    inFlight--;
  }
}
const parallel = (thunks) => Promise.all(thunks.map((thunk) => thunk().catch(() => null)));
const pipeline = () => { throw new Error("pipeline is not used by this script"); };

let result = null, error = null;
try {
  result = await body(agent, parallel, pipeline, () => {}, (m) => logs.push(m), scenario.args, { total: null });
} catch (e) {
  error = String(e.message ?? e);
}
console.log(JSON.stringify({ result, error, calls, maxInFlight, reads, logs, items }));
