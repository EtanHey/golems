#!/usr/bin/env bun
import { existsSync, readFileSync, statSync } from "node:fs";
import path from "node:path";
import os from "node:os";
import { fileURLToPath } from "node:url";

import { deliveryOrigins, handoffPath, sha256 } from "../src/hosted-delivery.mjs";
import { spawnSync } from "node:child_process";
import { writePublishHandoff } from "../src/prepare-hosted.mjs";
import { resolveHomeDir } from "../vendor/narrationlayer/src/home-dirs.ts";
import { designReportPath, recordPublishedDesign } from "../src/design-history.mjs";
import { checkPublishedDesign, writeDesignReport } from "../src/design-preservation.mjs";
import { validateAudioDashboardEvidence, formatReport } from "../src/audio-dashboard-evidence.mjs";
import { buildReceiptsPath } from "../src/build-receipts.mjs";

const SKILL_ROOT = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "..");

function expandHome(v) {
  if (v === "~") return os.homedir();
  if (v?.startsWith?.("~/")) return path.join(os.homedir(), v.slice(2));
  return v;
}
function fail(m) { console.error(`[validate-evidence] FATAL: ${m}`); process.exit(1); }

function parseArgs(argv) {
  const a = {};
  for (let i = 0; i < argv.length; i += 1) {
    const x = argv[i];
    if (x === "--spec") a.spec = argv[++i];
    else if (x === "--first-build") a.firstBuild = argv[++i];
    else if (x === "--job-dir") a.jobDir = argv[++i];
    else if (x === "--out") a.out = argv[++i];
    else if (x === "--prepare-publish") a.prepare = true;
    else if (x === "--segments-dir") a.segmentsDir = argv[++i];
    else if (x === "--delivery") a.delivery = argv[++i];
    else if (x === "--source-dir") a.sourceDir = argv[++i];
    else if (x === "--published") a.published = argv[++i];
    else if (x === "--json") a.json = true;
    else if (x === "-h" || x === "--help") a.help = true;
    else fail(`unknown argument: ${x}`);
  }
  return a;
}

function loadWords(p) {
  if (!existsSync(p)) return [];
  return JSON.parse(readFileSync(p, "utf8"))
    .map((w) => ({ word: String(w.word ?? w.text ?? "").trim(), start: Number(w.start), end: Number(w.end) }))
    .filter((w) => w.word && Number.isFinite(w.start) && Number.isFinite(w.end));
}

const args = parseArgs(process.argv.slice(2));
if (args.help) { console.log("usage: bun scripts/validate-evidence.mjs --spec <job.json> [--first-build <reason>] [--job-dir <dir>] [--out <html>] [--prepare-publish | --delivery <receipt.json>] [--source-dir <prepared directory>] [--segments-dir <segments>] [--json]"); process.exit(0); }
if (args.prepare && args.delivery) fail("--prepare-publish and --delivery are mutually exclusive");
if (!args.spec) fail("--spec is required");
const specPath = path.resolve(expandHome(args.spec));
if (!existsSync(specPath)) fail(`spec not found: ${specPath}`);
const spec = JSON.parse(readFileSync(specPath, "utf8"));

const jobId = spec.id || "audio-dashboard-job";
const outPath = path.resolve(expandHome(args.out || spec.outputPath || ""));
if (!existsSync(outPath)) fail(`rendered dashboard not found: ${outPath} (run build-dashboard.mjs first)`);

const html = readFileSync(outPath, "utf8");
const specRelative = value => path.resolve(path.dirname(specPath), expandHome(value));
let segmentsDir;
if (args.jobDir) segmentsDir = path.join(path.resolve(expandHome(args.jobDir)), "segments");
else if (spec.segmentsDir) segmentsDir = specRelative(spec.segmentsDir);
else if (spec.jobDir) segmentsDir = path.join(specRelative(spec.jobDir), "segments");
else if (existsSync(buildReceiptsPath(outPath))) {
  const receipts = JSON.parse(readFileSync(buildReceiptsPath(outPath), "utf8"));
  if (receipts.artifactSha256 === sha256(html) && typeof receipts.segmentsDir === "string" && receipts.segmentsDir) {
    segmentsDir = path.resolve(path.dirname(outPath), receipts.segmentsDir);
  }
}
segmentsDir ||= path.join(resolveHomeDir("data"), "jobs", jobId, "segments");
const matchedScenes = spec.scenes.filter(s => {
  const dir = path.join(segmentsDir, s.id);
  return existsSync(dir) && statSync(dir).isDirectory();
}).length;
if (!matchedScenes) fail(`JOB_DIR_SCENE_MISMATCH: ${segmentsDir} has 0 of ${spec.scenes.length} scene ids; pass --job-dir`);
const perScene = [];
for (const s of spec.scenes) {
  const words = loadWords(path.join(segmentsDir, s.id, "words.json"));
  perScene.push({ id: s.id, script: s.script, words });
}
const first = perScene.find((s) => s.words.length) || perScene[0];

const handoff = existsSync(handoffPath(outPath)) ? JSON.parse(readFileSync(handoffPath(outPath), "utf8")) : null;
const sourceDir = args.sourceDir ? path.resolve(expandHome(args.sourceDir)) : handoff?.sourcePath ? path.resolve(path.dirname(outPath), handoff.sourcePath) : null;
const sourceFile = sourceDir && path.join(sourceDir, 'index.html');
const sourceHtml = sourceFile && existsSync(sourceFile) ? readFileSync(sourceFile, 'utf8') : null;
const evidence = {
  generator: `skills/golem-powers/audio-dashboard/vendor/agent-html/lib/render-v4.mjs (via build-dashboard.mjs)`,
  outputPath: outPath,
  wordsJson: first.words,
  timingData: {
    realWordTiming: true,
    script: perScene.map((s) => s.script).join(" "),
    scenes: perScene.map((s) => ({ realWordTiming: true, script: s.script, words: s.words })),
  },
  html,
  dashboardId: spec.id,
  stage: args.prepare ? "pre-publish" : "delivery", sourceHtml,
  approvedDeliveryOrigins: deliveryOrigins(),
  delivery: args.delivery ? JSON.parse(readFileSync(expandHome(args.delivery), "utf8")) : null,
  handoff,
};

const backfilled = evidence.delivery?.backfilled === true;
const preservation = backfilled ? { verdict: "NOT_RUN", status: "BACKFILL" } : args.delivery ? JSON.parse(readFileSync(designReportPath(outPath), "utf8")) : await checkPublishedDesign(spec, outPath, html, { firstBuild: args.firstBuild });
if (!backfilled && !args.delivery) writeDesignReport(outPath, html, preservation);
const result = validateAudioDashboardEvidence(evidence);
if (sha256(readFileSync(outPath)) !== sha256(html) || sourceFile && sourceHtml !== null && sha256(readFileSync(sourceFile)) !== sha256(sourceHtml)) {
  result.verdict = "REJECTED"; result.violations.push({ code: "EVIDENCE_SOURCE_CHANGED", evidence: "HTML changed during design verification; rerun evidence." });
}
result.designPreservation = preservation;
if (!backfilled && preservation.verdict !== "PASS") { result.verdict = "REJECTED"; result.violations.push(...preservation.violations); }
if (["PASS", "PASS_DEPRECATED_RUNTIME"].includes(result.verdict)) {
  const receipts = readFileSync(outPath.replace(/\.html$/i, '') + '.receipts.json');
  if (evidence.handoff?.buildReceiptsSha256 !== sha256(receipts)) {
    result.verdict = "REJECTED"; result.violations.push({ code: "BUILD_RECEIPTS_SHA_MISMATCH", evidence: "BUILD receipts changed after the handoff." });
  }
}
if (args.delivery && !backfilled && (preservation.lineage !== handoff?.design?.lineage || preservation.predecessorSha256 !== handoff?.design?.predecessorSha256 || preservation.admission !== handoff?.design?.admission ||
    (preservation.admission === "FIRST_IN_LINEAGE" && ["reason", "approvedBy"].some(k => preservation.firstInLineage?.[k] !== handoff?.design?.firstInLineage?.[k])) ||
    (preservation.admission === "REDESIGN_APPROVED" && ["reason", "approvedBy", "from"].some(k => preservation.redesign?.[k] !== handoff?.design?.redesign?.[k])))) {
  result.verdict = "REJECTED"; result.violations.push({ code: "DELIVERY_DESIGN_MISMATCH", evidence: "Design report must bind the handoff lineage, admission and predecessor." });
}
if (result.verdict === "READY_FOR_HOSTED_PUBLISH") {
  const qa = spec.type === "decision-flow" ? "verify-decision-flow.mjs" : "verify-cinema.mjs";
  const checked = spawnSync("bun", [path.join(SKILL_ROOT, "vendor/qa", qa), outPath], { encoding: "utf8" });
  if (checked.status !== 0) fail(`QA_REJECTED: ${checked.stderr || checked.stdout}`);
  writePublishHandoff({ spec, specPath, outputPath: outPath, segmentsDir: args.segmentsDir ? path.resolve(expandHome(args.segmentsDir)) : segmentsDir, html, firstBuild: args.firstBuild });
}
if (result.verdict === "PASS") {
  try { recordPublishedDesign(spec, outPath, html, evidence); }
  catch (error) { result.verdict = "REJECTED"; result.violations.push({ code: error.message, evidence: "Accepted lineage was not advanced." }); }
}
if (args.json) console.log(JSON.stringify(result, null, 2));
else {
  console.log(formatReport(result));
  console.log(`\nflags: realWordTiming=${result.realWordTiming} realTranscript=${result.realTranscript} wordClickSeek=${result.wordClickSeek} hostedDelivery=${result.hostedDelivery}`);
  console.log(`scenes validated: ${perScene.length} (words: ${perScene.map((s) => `${s.id}=${s.words.length}`).join(", ")})`);
}
process.exit(result.verdict === "PASS_DEPRECATED_RUNTIME" ? 5 : result.verdict === "BACKFILL_ACCOUNT_PROVEN" ? 4 : ["PASS", "READY_FOR_HOSTED_PUBLISH"].includes(result.verdict) ? 0 : 3);
