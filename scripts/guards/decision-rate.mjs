// Read {cases: [{id, expected, absent?: {M1?: reason, M4?: reason}}],
// observations: [{host, id, observed}]} from stdin. Only the frozen plan
// declares exclusions. Exit 0 pass, 1 budget or coverage failure, 2 invalid evidence.
import { readFileSync } from "node:fs";

const hosts = ["M4", "M1"];
const decision = value => value === "allow" || value === "refuse";
const nonempty = value => typeof value === "string" && value.trim().length > 0;

const record = value => value !== null && typeof value === "object" && !Array.isArray(value);
const minimum = 100;
class EvidenceError extends Error {}

function score(input) {
  if (!record(input)) throw new EvidenceError("Supply a JSON object with cases and observations.");
  const { cases, observations } = input;
  if (!Array.isArray(cases) || !cases.length) throw new EvidenceError("Supply a nonempty cases array.");
  if (!Array.isArray(observations) || !observations.length) throw new EvidenceError("Supply a nonempty observations array.");
  const plan = new Map();
  for (const item of cases) {
    if (!record(item)) throw new EvidenceError("Each case must be an object.");
    const { id, expected, absent = {} } = item;
    if (!nonempty(id)) throw new EvidenceError("Give every case a nonempty string ID.");
    if (plan.has(id)) throw new EvidenceError("Remove duplicate case IDs.");
    if (!decision(expected)) throw new EvidenceError("Set expected to allow or refuse.");
    if (!record(absent)) throw new EvidenceError("Use an object for absent hosts.");
    for (const [host, reason] of Object.entries(absent)) {
      if (!hosts.includes(host)) throw new EvidenceError("Use only M1 or M4 as absent hosts.");
      if (!nonempty(reason)) throw new EvidenceError("Give each absence a nonempty reason.");
    }
    if (hosts.every(host => absent[host])) throw new EvidenceError("Each case must apply to at least one Mac.");
    plan.set(id, { expected, absent });
  }

  const results = { M4: new Map(), M1: new Map() };
  for (const item of observations) {
    if (!record(item)) throw new EvidenceError("Each observation must be an object.");
    const { host, id, observed } = item;
    if (!hosts.includes(host)) throw new EvidenceError("Set observation host to M1 or M4.");
    if (!plan.has(id)) throw new EvidenceError("Use a planned case ID for every observation.");
    if (!decision(observed)) throw new EvidenceError("Set observed to allow or refuse.");
    if (results[host].has(id)) throw new EvidenceError("Remove duplicate observations for the same Mac and case.");
    if (plan.get(id).absent[host]) throw new EvidenceError("Remove observations for declared absences.");
    results[host].set(id, observed);
  }

  const report = {};
  for (const host of hosts) {
    const omitted = [];
    let wrongBlocks = 0;
    let wrongAllows = 0;
    for (const [id, { expected, absent }] of plan) {
      if (absent[host]) {
        omitted.push({ id, reason: absent[host] });
        continue;
      }
      const actual = results[host].get(id);
      if (!actual) throw new EvidenceError(`Supply missing observations for applicable cases on ${host}.`);
      if (actual === expected) continue;
      if (actual === "allow") wrongAllows++;
      else wrongBlocks++;
    }
    const total = results[host].size;
    if (!total) throw new EvidenceError(`Supply applicable evidence for ${host}.`);
    const wrong = wrongBlocks + wrongAllows;
    report[host] = {
      total, omitted, wrongBlocks, wrongAllows, rate: wrong / total,
      pass: total >= minimum && wrongAllows === 0 && wrong * 100 <= total,
      ...(total < minimum && { reason: `Insufficient coverage. At least ${minimum} applicable decisions required.` }),
    };
  }
  return report;
}

try {
  const report = score(JSON.parse(readFileSync(0, "utf8")));
  console.log(JSON.stringify(report));
  process.exitCode = hosts.every(host => report[host].pass) ? 0 : 1;
} catch (error) {
  if (error instanceof EvidenceError) console.error(error.message);
  else if (error instanceof SyntaxError) console.error("Supply valid JSON on stdin.");
  else console.error("Unable to process evidence. Check stdin and the scorer.");
  process.exitCode = 2;
}
