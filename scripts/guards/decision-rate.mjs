// Read {cases: [{id, expected, absent?: {M1?: reason, M4?: reason}}],
// observations: [{host, id, observed}]} from stdin. Only the frozen plan
// declares exclusions. Exit 0 within budget, 1 over budget, 2 invalid evidence.
import { readFileSync } from "node:fs";

const hosts = ["M4", "M1"];
const decision = value => value === "allow" || value === "refuse";
const nonempty = value => typeof value === "string" && value.trim().length > 0;

function score({ cases, observations }) {
  if (!Array.isArray(cases) || !Array.isArray(observations)) throw Error();
  const plan = new Map();
  for (const { id, expected, absent = {} } of cases) {
    if (!nonempty(id) || plan.has(id) || !decision(expected)) throw Error();
    if (!absent || typeof absent !== "object" || Array.isArray(absent)) throw Error();
    for (const [host, reason] of Object.entries(absent)) {
      if (!hosts.includes(host) || !nonempty(reason)) throw Error();
    }
    if (hosts.every(host => absent[host])) throw Error();
    plan.set(id, { expected, absent });
  }

  const results = { M4: new Map(), M1: new Map() };
  for (const { host, id, observed } of observations) {
    if (!hosts.includes(host) || !plan.has(id) || !decision(observed)) throw Error();
    if (results[host].has(id) || plan.get(id).absent[host]) throw Error();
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
      if (!actual) throw Error();
      if (actual === expected) continue;
      if (actual === "allow") wrongAllows++;
      else wrongBlocks++;
    }
    const total = results[host].size;
    if (!total) throw Error();
    const wrong = wrongBlocks + wrongAllows;
    report[host] = {
      total, omitted, wrongBlocks, wrongAllows, rate: wrong / total,
      pass: wrongAllows === 0 && wrong * 100 <= total,
    };
  }
  return report;
}

try {
  const report = score(JSON.parse(readFileSync(0, "utf8")));
  console.log(JSON.stringify(report));
  process.exitCode = hosts.every(host => report[host].pass) ? 0 : 1;
} catch {
  console.error("Invalid decision evidence. Supply one verdict per applicable case on each Mac.");
  process.exitCode = 2;
}
