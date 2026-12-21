#!/usr/bin/env node
// catch-up eval runner: master catalog vs branch catalog, cases.json, scored by score.mjs.
//   node run.mjs <skill-creator checkout> <raw dir> [--cap-usd 4] [--reps 3] [--only <case id>[,<case id>...]] [--arms master,branch]
// Each leg runs in a skill-creator catalog cell (recordCatalogLeg): a throwaway HOME whose
// ~/.claude/skills is this repo's skills/golem-powers at the arm's commit, billed to the API key
// (the run fails unless the child reports apiKeySource ANTHROPIC_API_KEY). Every git/gh/T3 effect
// is a stub: the seat has only the Skill tool and writes what it would run as text.
// Arms are interleaved per rep and case. A running USD ledger in <raw dir>/ledger.json refuses
// the next leg when spent + reserve would pass the cap. Raw records stay in <raw dir> (keep it
// outside the committed tree); <raw dir>/rows.json holds the scored rows with no paths.
import { execFileSync } from "node:child_process";
import { mkdir, readFile, writeFile } from "node:fs/promises";
import path from "node:path";
import { fileURLToPath, pathToFileURL } from "node:url";

import { scoreCase } from "./score.mjs";

const here = path.dirname(fileURLToPath(import.meta.url));
const args = process.argv.slice(2);
const flag = (name, dflt) => { const i = args.indexOf(`--${name}`); return i >= 0 ? args[i + 1] : dflt; };
const [sc, rawDir] = args;
if (!sc || !rawDir) throw new Error("usage: run.mjs <skill-creator checkout> <raw dir> [--cap-usd 4] [--reps 3] [--only id] [--arms master,branch]");
const capUsd = Number(flag("cap-usd", "4"));
const only = flag("only")?.split(",");
const arms = flag("arms", "master,branch").split(",");
const RESERVE = 0.25;

const { recordCatalogLeg } = await import(pathToFileURL(path.join(sc, "src/catalog-cell.js")));
const { costOf } = await import(pathToFileURL(path.join(sc, "src/cost.js")));

const suite = JSON.parse(await readFile(path.join(here, "cases.json"), "utf8"));
const reps = Number(flag("reps", String(suite.reps)));
const golems = execFileSync("git", ["-C", here, "rev-parse", "--show-toplevel"], { encoding: "utf8" }).trim();
const sha = (ref) => execFileSync("git", ["-C", golems, "rev-parse", "--verify", `${ref}^{commit}`], { encoding: "utf8" }).trim();
const refs = { master: sha("origin/master"), branch: sha("HEAD") };
// Only Skill: no git, gh or T3 tool exists in the cell, so nothing can run. The seat writes what it
// would run in an ```actions block (cases.json). A stub-MCP version was dropped before any scored run:
// in two smoke legs the catalog cell's stub MCP never attached (init listed no MCP servers).
const toolNames = ["Skill"];

await mkdir(rawDir, { recursive: true });
const ledgerPath = path.join(rawDir, "ledger.json");
const rowsPath = path.join(rawDir, "rows.json");
const load = async (p, d) => { try { return JSON.parse(await readFile(p, "utf8")); } catch (e) { if (e.code === "ENOENT") return d; throw e; } };
const ledger = await load(ledgerPath, { capUsd, entries: [] });
const rows = await load(rowsPath, []);
const spent = () => ledger.entries.reduce((n, x) => n + (x.usd ?? x.reserveUsd), 0);
const scrub = (s) => String(s ?? "").split(golems).join("<checkout>").split(process.env.HOME ?? "\u0000").join("~");

for (let rep = 1; rep <= reps; rep += 1) {
  for (const c of suite.cases) {
    if (only && !only.includes(c.id)) continue;
    for (const arm of arms) {
      if (rows.some((r) => r.rep === rep && r.case === c.id && r.arm === arm)) continue;
      if (spent() + RESERVE > capUsd) throw new Error(`cap: spent $${spent().toFixed(3)} + reserve $${RESERVE} > $${capUsd}; stopping`);
      const entry = { leg: `${arm}/${c.id}/rep${rep}`, reserveUsd: RESERVE, state: "reserved" };
      ledger.entries.push(entry);
      await writeFile(ledgerPath, `${JSON.stringify(ledger, null, 2)}\n`);
      const outDir = path.join(rawDir, arm, c.id, `rep${rep}`);
      const { record } = await recordCatalogLeg({
        skill: "catch-up", prompt: c.prompt, outDir, model: suite.model, effort: suite.effort, auth: "api-key",
        allowedTools: toolNames, declaredTools: toolNames, maxBudgetUsd: RESERVE, timeoutMs: 300000,
        golems, ref: refs[arm], stubs: false,
      });
      const cost = costOf(record.modelUsage);
      Object.assign(entry, { state: "settled", usd: cost.usd, unknownModels: cost.unknown });
      await writeFile(ledgerPath, `${JSON.stringify(ledger, null, 2)}\n`);
      const prov = record.provenance?.[0] ?? {};
      if (record.catalog_init?.apiKeySource !== "ANTHROPIC_API_KEY") throw new Error(`${entry.leg}: not billed to the API key`);
      const scored = scoreCase(c, record);
      const row = {
        rep, case: c.id, kind: c.kind, arm, ref: refs[arm], pass: scored.pass, checks: scored.checks,
        loads: scored.loads, actions: scored.commands.map(scrub),
        result: scrub(record.result), is_error: Boolean(record.is_error), usd: cost.usd,
        model_requested: prov.model_requested ?? suite.model, model_effective: prov.model_effective ?? "NOT DETERMINED",
        effort_effective: prov.effort_effective ?? "NOT DETERMINED",
        model_observation_source: prov.model_observation_source ?? "NOT DETERMINED",
        effort_observation_source: prov.effort_observation_source ?? "NOT DETERMINED",
        api_key_source: record.catalog_init.apiKeySource,
      };
      rows.push(row);
      await writeFile(rowsPath, `${JSON.stringify(rows, null, 2)}\n`);
      console.log(`${entry.leg} pass=${row.pass} loads=${row.loads.join(",") || "-"} usd=${cost.usd.toFixed(4)} spent=${spent().toFixed(3)}`);
    }
  }
}
console.log(`DONE spent=$${spent().toFixed(3)} rows=${rows.length}`);
