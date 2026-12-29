#!/usr/bin/env node

import { mkdir, open, readdir, rename, unlink, writeFile } from "node:fs/promises";
import { realpathSync } from "node:fs";
import { basename, dirname, join, resolve } from "node:path";
import { fileURLToPath } from "node:url";

import { spawn } from "node:child_process";

import { verifyRunDelivery, stageFailure } from "./stalker-run-contract.mjs";

const canonicalPath = (candidate) => { try { return realpathSync(candidate); } catch { return resolve(candidate); } };
const SCRIPT_DIR = dirname(fileURLToPath(import.meta.url));
const DEFAULT_REPO_ROOT = resolve(SCRIPT_DIR, "../..");
const SCHEDULE_MINUTES = 7 * 60 + 30;

function timestampSeconds(timestamp) {
  const [minutes, seconds] = timestamp.split(":").map(Number);
  return minutes * 60 + seconds;
}

export function parseGems(markdown) {
  const headings = [...markdown.matchAll(/^### \[(\d+):(\d{2})\] Segment \d+(?: \([^)]*\))? (.+)$/gm)];
  return headings.map((heading, index) => {
    const start = heading.index;
    const end = headings[index + 1]?.index ?? markdown.length;
    const block = markdown.slice(start, end);
    const score = Number(block.match(/\*\*Score:\*\*\s*(\d+)\/10/)?.[1] ?? 0);
    const type = block.match(/\*\*Type:\*\*\s*([^\n|]+)/)?.[1]?.trim() ?? "other";
    const gist = block.match(/\*\*Gist:\*\*\s*([^\n]+)/)?.[1]?.trim() ?? "";
    const timestamp = `${heading[1]}:${heading[2]}`;
    return {
      timestamp,
      seconds: timestampSeconds(timestamp),
      title: heading[3].trim(),
      score,
      type,
      gist,
      volumeSpike: /\*\*Volume spike:\*\*\s*yes/i.test(block),
      chatSpike: /\*\*Chat spike:\*\*\s*yes/i.test(block),
    };
  }).filter((gem) => gem.score > 0 && gem.title);
}

async function atomicWrite(path, content) {
  await mkdir(dirname(path), { recursive: true });
  const temporary = join(dirname(path), `.${basename(path)}.new-${process.pid}`);
  await writeFile(temporary, content);
  await rename(temporary, path);
}

function idtClock(now) {
  const values = Object.fromEntries(new Intl.DateTimeFormat("en-CA", {
    year: "numeric",
    month: "2-digit",
    day: "2-digit",
    hour: "2-digit",
    minute: "2-digit",
    hourCycle: "h23",
    timeZone: "Asia/Jerusalem",
  }).formatToParts(now).map(({ type, value }) => [type, value]));
  return {
    date: `${values.year}-${values.month}-${values.day}`,
    minutes: Number(values.hour) * 60 + Number(values.minute),
  };
}

async function eligibleRuns(stalkerRoot, date) {
  const entries = await readdir(stalkerRoot, { withFileTypes: true });
  const candidates = entries
    .filter((entry) => entry.isDirectory()
      && entry.name.match(/^.+-(\d{4}-\d{2}-\d{2})(?:-\d{6})?$/)?.[1] === date)
    .map((entry) => join(stalkerRoot, entry.name))
    .sort();
  const inspected = await Promise.all(candidates.map(async (runDir) => {
    const names = new Set(await readdir(runDir).catch(() => []));
    return names.has(".stage-process.done") && names.has(".stage-scoring.done") ? runDir : null;
  }));
  return inspected.filter(Boolean);
}

async function ingestRun(runDir) {
  // A file, not a pipe: a store process that outlives the ingest cannot keep us waiting.
  const path = join(runDir, `.ingest-${process.pid}.log`);
  const log = await open(path, 'w+');
  try {
    await unlink(path);
    const code = await new Promise((resolve, reject) => {
      const child = spawn(join(SCRIPT_DIR, 'stalker-brainlayer.sh'), ['ingest-run', runDir], {
        detached: true, stdio: ['ignore', 'ignore', log.fd],
        env: {...process.env, DELIVERY_SUPERVISED: '1'},
      });
      const timer = setTimeout(() => { try { process.kill(-child.pid, 'SIGKILL'); } catch {} }, 15 * 60 * 1000);
      child.once('error', error => { clearTimeout(timer); reject(stageFailure(8, error.message)); });
      child.once('close', code => { clearTimeout(timer); resolve(code); });
    });
    const {buffer} = await log.read(Buffer.alloc((await log.stat()).size), {position: 0});
    process.stderr.write(buffer);
    if (code === 75) throw Object.assign(stageFailure(8, 'BrainLayer delivery is on hold'), {held: holdLine(runDir, buffer)});
    if (code !== 0) throw stageFailure(8, 'BrainLayer ingest failed or timed out');
  } finally { await log.close(); }
}

// Only our own sentence goes into the receipt. The store's output may quote the digest,
// even with such a sentence in it, but the writer speaks after the store has ended.
function holdLine(runDir, output) {
  const run_name = basename(runDir);
  const lines = String(output).split('\n');
  const starts = [`Check BrainLayer or the configured store for run ${run_name} `, `Digest delivery failed for run ${run_name} `];
  const reason = lines.findLast(line => starts.some(start => line.startsWith(start)))
    ?? 'BrainLayer delivery is on hold, so read the job log and retry ingest-run';
  const digest = reason.match(/ digest hash ([0-9a-f]{12})/)?.[1];
  return {run_name, ...(digest && {digest}), reason};
}

function validatedSummary(runDir, result) {
  const runName = basename(runDir);
  if (result?.mode === 'digest-only' && result.status === 'complete' && result.runName === runName && result.brainlayerChunkId) {
    return {run_name: runName, digest_path: result.digestPath, brainlayer_chunk_id: result.brainlayerChunkId, contract_check: result.skipped ? 'reverified' : 'completed'};
  }
  let url;
  try { url = new URL(result?.dashboardUrl); }
  catch { throw stageFailure(7, `${runName} completion returned no valid dashboard URL`); }
  if (result?.status !== "complete" || result.runName !== runName || !["http:", "https:"].includes(url.protocol)) {
    throw stageFailure(7, `${runName} completion did not return a verified receipt`);
  }
  return {
    run_name: runName,
    dashboard_url: url.href,
    contract_check: result.skipped === true ? "reverified" : "completed",
  };
}

function legacyBypass(options) {
  if (options.sync === false) return stageFailure(7, "hub sync cannot be skipped");
  if (options.verifyLive === false) return stageFailure(7, "live verification cannot be skipped");
  return null;
}

function failureReceipt(date, error, runName, held) {
  return {
    ts: new Date().toISOString(),
    status: "failed",
    date,
    stage: error?.stage ?? 6,
    reason: String(error?.message ?? error),
    ...(runName ? { run_name: runName } : {}),
    ...(held.length ? { held } : {}),
  };
}

export async function runMorningDigest(options = {}) {
  const date = options.date;
  const repoRoot = resolve(options.repoRoot ?? DEFAULT_REPO_ROOT);
  const stalkerRoot = join(repoRoot, "docs.local/stalker-golem");
  const receiptPath = join(stalkerRoot, "LAST-RUN.json");
  let runName;
  const held = [];

  try {
    if (!/^\d{4}-\d{2}-\d{2}$/.test(date ?? "")) throw stageFailure(6, "date must be YYYY-MM-DD");
    const bypass = legacyBypass(options);
    if (bypass) throw bypass;

    const runDirs = await eligibleRuns(stalkerRoot, date);
    if (runDirs.length === 0) {
      const clock = idtClock(options.now ?? new Date());
      if (clock.date === date && clock.minutes < SCHEDULE_MINUTES) {
        return { status: "not-ready", date, eligibleRunCount: 0 };
      }
      throw stageFailure(6, `no eligible Stalker runs found for ${date}`);
    }

    const complete = options.completeImpl
      ?? (await import("./stalker-complete-run.mjs")).completeRun;
    const runs = [];
    for (const runDir of runDirs) {
      runName = basename(runDir);
      let result = await complete(runDir, {
        repoRoot,
        dashboardEnabled: options.dashboardEnabled,
        orchestratorRoot: options.orchestratorRoot,
        hubOrigin: options.hubOrigin,
        fetchImpl: options.fetchImpl,
        generateImpl: options.generateImpl,
        syncImpl: options.syncImpl,
      });
      try { await (options.ingestImpl ?? ingestRun)(runDir); }
      catch (error) {
        if (!error.held) throw error;
        held.push(error.held);
        continue;
      }
      const skipped = result.skipped;
      result = await (options.verifyImpl ?? verifyRunDelivery)(runDir, {requireBrainlayer: true, fetchImpl: options.fetchImpl});
      runs.push(validatedSummary(runDir, {...result, skipped}));
    }
    if (held.length) {
      runName = undefined;
      throw stageFailure(8, `BrainLayer delivery is on hold for ${held.map(hold => hold.run_name).join(", ")}`);
    }
    const receipt = { ts: new Date().toISOString(), status: "complete", date, runs };
    await atomicWrite(receiptPath, `${JSON.stringify(receipt, null, 2)}\n`);
    return { status: "complete", date, runCount: runs.length, runs };
  } catch (error) {
    const receipt = failureReceipt(date, error, runName, held);
    await atomicWrite(receiptPath, `${JSON.stringify(receipt, null, 2)}\n`);
    throw error;
  }
}

function currentIdtDate() {
  return idtClock(new Date()).date;
}

function optionValue(args, name, fallback) {
  const index = args.indexOf(name);
  return index === -1 ? fallback : args[index + 1];
}

async function main(argv) {
  if (argv.includes("--skip-notify")) throw stageFailure(6, "--skip-notify is retired");
  const result = await runMorningDigest({
    date: optionValue(argv, "--date", currentIdtDate()),
    sync: !argv.includes("--skip-sync"),
    verifyLive: !argv.includes("--skip-live-verify"),
    repoRoot: optionValue(argv, "--repo-root", DEFAULT_REPO_ROOT),
    orchestratorRoot: optionValue(argv, "--orchestrator-root", undefined),
    hubOrigin: optionValue(argv, "--hub-origin", undefined),
  });
  process.stdout.write(`${JSON.stringify(result)}\n`);
}

if (process.argv[1] && canonicalPath(process.argv[1]) === canonicalPath(fileURLToPath(import.meta.url))) {
  main(process.argv.slice(2)).catch((error) => {
    process.stderr.write(`STALKER_MORNING_DIGEST_FAILED ${error.stack ?? error}\n`);
    process.exitCode = 1;
  });
}
