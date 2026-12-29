import {
  closeSync, fsyncSync, lstatSync, mkdirSync, openSync,
  readdirSync, readFileSync, renameSync, unlinkSync, writeFileSync,
} from "node:fs";
import { createHash, randomUUID } from "node:crypto";
import { basename, dirname, join, relative } from "node:path";
import { isDeepStrictEqual } from "node:util";

export const PLAN_DIR = "_drive-filing";
const recoveryRoot = "docs.local/" + PLAN_DIR + "/recovery";
const digest = (bytes) => createHash("sha256").update(bytes).digest("hex");
const json = (value) => JSON.stringify(value, null, 2) + "\n";

export function describeEntry(stat) {
  return {
    identity: `${stat.dev}:${stat.ino}`,
    kind: stat.isFile() ? "file" : stat.isDirectory() ? "directory" : "other",
  };
}

function entry(path) {
  const stat = lstatSync(path, { bigint: true, throwIfNoEntry: false });
  return stat && describeEntry(stat);
}

function syncDir(path) {
  const fd = openSync(path, "r");
  try { fsyncSync(fd); } finally { closeSync(fd); }
}

function privateDir(path, create = false) {
  if (create) {
    mkdirSync(path, { mode: 0o700 });
    syncDir(dirname(path));
  }
  const stat = lstatSync(path, { bigint: true });
  const mask = basename(path) === PLAN_DIR ? 0o022n : 0o077n;
  if (!stat.isDirectory() || stat.uid !== BigInt(process.getuid()) || (stat.mode & mask)) {
    throw new Error(`unsafe rollup directory: ${path}`);
  }
  return describeEntry(stat).identity;
}

function readJson(path) {
  try {
    if (entry(path)?.kind !== "file") throw new Error();
    return JSON.parse(readFileSync(path, "utf8"));
  } catch {
    throw new Error(`cannot read rollup JSON: ${path}`);
  }
}

// Stage in the journal, flush the contents, then publish the whole record.
// Only mutable progress may replace an earlier file.
function save(path, value, publish) {
  const staged = join(dirname(path), ".rollup-" + randomUUID() + ".tmp");
  writeFileSync(staged, json(value), { flag: "wx", flush: true, mode: 0o600 });
  publish(staged, path);
  syncDir(dirname(path));
}

function saveProgress(record) {
  save(record.intent.progressFile, record.progress, renameSync);
}

function paths(dir, id) {
  return {
    planFile: join(dir, `rollup-plan-${id}.json`),
    progressFile: join(dir, `rollup-progress-${id}.json`),
    handoffFile: join(dir, `rollup-handoff-${id}.json`),
  };
}

const completion = (path) => path.replace(/rollup-plan-([^/]+)$/, "rollup-complete-$1");
const slot = (id, i) => `${recoveryRoot}/${id}-${i}`;
const candidates = (m) => [m.from, m.to, m.recovery].filter(Boolean);
const key = (m) => JSON.stringify([m.from, m.to, m.identity]);
const matches = (m, obj) => obj && obj.identity === m.identity && (!m.kind || m.kind === obj.kind);

function makeIntent(plan, scanned, dir, publish) {
  const id = plan.now + "-" + randomUUID();
  const moves = plan.moves.map((m, i) => {
    const info = scanned.get(m.from);
    if (info.kind === "other") throw new Error(`unsupported rollup entry: ${m.from}`);
    return { ...m, ...info, ...(info.kind === "file" ? { recovery: slot(id, i) } : {}) };
  });
  const intent = { ...plan, phase: "intent", moveVersion: 2, ...paths(dir, id), moves };
  if (moves.some((m) => m.recovery)) {
    const root = join(plan.repo, recoveryRoot);
    intent.recoveryIdentity = privateDir(root, !entry(root));
  }
  save(intent.planFile, intent, publish);
  return { intent, progress: { planFile: intent.planFile, complete: false, moves: [] } };
}

function checkIntent(intent, repo, files, id) {
  const invalid = () => { throw new Error(`invalid rollup intent: ${files.planFile}`); };
  if (intent.repo !== repo || intent.phase !== "intent" || !Array.isArray(intent.moves)
    || Object.keys(files).some((k) => intent[k] !== files[k])
    || (intent.moveVersion !== undefined && intent.moveVersion !== 2)) invalid();
  for (const [i, m] of intent.moves.entries()) {
    if (!m.from.startsWith("docs.local/") || m.from.startsWith("docs.local/" + PLAN_DIR + "/")
      || relative(repo, join(repo, m.from)) !== m.from || !m.identity
      || dirname(dirname(m.to)) !== dirname(m.from) || !/^\d{4}-\d{2}$/.test(basename(dirname(m.to)))
      || basename(m.to) !== basename(m.from)) invalid();
    if (intent.moveVersion === 2 && !["directory", "file"].includes(m.kind)) invalid();
    const recovery = intent.moveVersion === 2 && m.kind === "file" ? slot(id, i) : undefined;
    if (m.recovery !== recovery) invalid();
  }
}

function observe(intent, move) {
  const repo = intent.repo;
  if (move.recovery && privateDir(join(repo, recoveryRoot)) !== intent.recoveryIdentity) {
    throw new Error(`rollup recovery directory changed: ${intent.progressFile}`);
  }
  const observed = {};
  for (const path of candidates(move)) {
    let parent = repo;
    for (const part of dirname(path).split("/")) {
      parent = join(parent, part);
      const dir = entry(parent);
      if (!dir) break;
      if (dir.kind !== "directory") throw new Error(`unexpected rollup parent: ${parent}`);
    }
    const obj = entry(join(repo, path));
    if (obj) observed[path] = obj;
  }
  return observed;
}

function setState(record, index, state, seen, extra = {}) {
  const move = record.intent.moves[index];
  record.progress.moves[index] = { ...move, state, locations: Object.keys(seen), ...extra };
}

function conflict(record, index, reason, restore) {
  const { intent } = record;
  const m = intent.moves[index];
  record.progress.complete = false;
  const report = () => {
    let observed;
    try {
      observed = observe(intent, m);
    } catch (error) {
      // An inaccessible parent prevents a safe inventory. Retain every
      // candidate name without following the unexpected entry.
      record.progress.moves[index] = { ...m, locations: candidates(m), state: "conflict", reason: error.message };
      saveProgress(record);
      throw new Error(`rollup recovery conflict: ${intent.progressFile} (${error.message})`);
    }
    setState(record, index, "conflict", observed, { observed, reason });
    saveProgress(record);
    return observed;
  };
  // Only the caller that just captured an unexpected regular file may
  // restore it. On interruption or a second save, leave the slot intact.
  const seen = report();
  if (restore && !seen[m.from] && matches(m, seen[m.to])
    && seen[m.recovery]?.kind === "file" && !matches(m, seen[m.recovery])) {
    try {
      restore(join(intent.repo, m.recovery), join(intent.repo, m.from));
    } catch (error) {
      reason += "; restore failed: " + error.message;
    }
    report();
  }
  throw new Error(`rollup recovery conflict: ${intent.progressFile} (${reason})`);
}

function retireCapture(record, i, restore) {
  const { intent } = record;
  const m = intent.moves[i];
  const clean = (s) => !s[m.from] && matches(m, s[m.to]) && matches(m, s[m.recovery]);
  const seen = observe(intent, m);
  if (!clean(seen)) conflict(record, i, "unexpected capture", restore);
  // A lone destination after a crash is ambiguous without this durable
  // proof. Recheck both links before retiring just the private duplicate.
  syncDir(dirname(join(intent.repo, m.to)));
  setState(record, i, "verified", seen, { captureVerified: true });
  saveProgress(record);
  if (!clean(observe(intent, m))) conflict(record, i, "capture changed");
  unlinkSync(join(intent.repo, m.recovery));
  syncDir(join(intent.repo, recoveryRoot));
}

// One interrupted batch can have several intents for the same pending
// source. Share proof only for that exact source, target and inode.
function reconcile(records, eligible) {
  const verified = new Set();
  for (const record of records) {
    const { intent, progress } = record;
    for (const [i, m] of intent.moves.entries()) {
      const previous = progress.moves[i];
      if (previous?.state === "conflict") conflict(record, i, previous.reason);
      if (!m.recovery) continue;
      if (observe(intent, m)[m.recovery]) {
        if (!["moving", "verified"].includes(previous?.state)) conflict(record, i, "occupied recovery slot");
        retireCapture(record, i);
      }
      const proof = progress.moves[i];
      if (proof?.captureVerified === true && ["verified", "moved"].includes(proof.state)) verified.add(key(m));
    }
  }
  for (const record of records) {
    const { intent, progress } = record;
    for (const [i, m] of intent.moves.entries()) {
      const seen = observe(intent, m);
      const atSource = matches(m, seen[m.from]);
      const atTarget = matches(m, seen[m.to]);
      const file = seen[m.to]?.kind === "file";
      if (Object.keys(seen).length !== 1 || !(atSource || atTarget)
        || (atTarget && file && !verified.has(key(m)))
        || (atSource && (verified.has(key(m)) || progress.moves[i]?.state === "moved"))) {
        conflict(record, i, "missing or conflicting move evidence");
      }
      if (atTarget) setState(record, i, "moved", seen, file ? { captureVerified: true } : {});
      else if (eligible.has(m.from)) setState(record, i, "pending", seen);
      else setState(record, i, "not-moved", seen, { reason: "no longer eligible under current credential/safety checks" });
    }
    saveProgress(record);
  }
}

function moveOne(record, i, { renameExclusive, linkExclusive }) {
  const { intent, progress } = record;
  const move = intent.moves[i];
  const from = join(intent.repo, move.from);
  const to = join(intent.repo, move.to);
  mkdirSync(dirname(to), { recursive: true });
  progress.moves[i] = { ...move, state: "moving", locations: candidates(move) };
  saveProgress(record);
  try {
    if (!matches(move, entry(from))) throw new Error("source changed");
    if (move.kind === "directory") {
      renameExclusive(from, to);
    } else {
      // The link anchors the original. Capture whichever entry occupies
      // the public name after the identity reads, never unlink that name.
      if (intent.recoveryIdentity.split(":")[0] !== move.identity.split(":")[0]) {
        throw new Error("EXDEV: recovery slot is on a different volume");
      }
      linkExclusive(from, to);
      if (!matches(move, entry(from)) || !matches(move, entry(to))) throw new Error("linked file changed");
      renameExclusive(from, join(intent.repo, move.recovery));
    }
  } catch (error) {
    conflict(record, i, error.message);
  }
  if (move.recovery) retireCapture(record, i, renameExclusive);
  const seen = observe(intent, move);
  if (Object.keys(seen).length !== 1 || !matches(move, seen[move.to])) conflict(record, i, "move changed");
  setState(record, i, "moved", seen, move.recovery ? { captureVerified: true } : {});
  saveProgress(record);
}

function openRecords(dir, repo) {
  const records = [];
  const names = new Set(readdirSync(dir).sort());
  for (const name of names) {
    if (/^rollup-progress-.*\.json$/.test(name) && !names.has(name.replace("rollup-progress-", "rollup-plan-"))) {
      throw new Error(`rollup recovery conflict: missing intent for ${join(dir, name)}`);
    }
    const id = /^rollup-plan-(.+)\.json$/.exec(name)?.[1];
    if (!id) continue;
    const files = paths(dir, id);
    const marker = completion(files.planFile);
    if (entry(marker)) {
      // A marker can skip parsing a settled intent only if both records
      // it completes still exist in this journal.
      const { handoffFile } = readJson(marker);
      if (typeof handoffFile !== "string" || dirname(handoffFile) !== dir
        || !/^rollup-handoff-.+\.json$/.test(basename(handoffFile))
        || entry(handoffFile)?.kind !== "file" || entry(files.progressFile)?.kind !== "file") {
        throw new Error(`rollup recovery conflict: incomplete receipt: ${files.progressFile}`);
      }
      continue;
    }
    const progress = entry(files.progressFile) ? readJson(files.progressFile)
      : { planFile: files.planFile, complete: false, moves: [] };
    // A completed pre-marker record is already settled. New runs stage
    // their marker before final progress, so an interrupted finish is visible.
    if (progress.complete && !entry(marker + ".ready") && entry(files.handoffFile)) continue;
    const intent = readJson(files.planFile);
    if (intent.phase === undefined && intent.version === 1) continue; // pre-intent inventory
    checkIntent(intent, repo, files, id);
    if (progress.planFile !== files.planFile || !Array.isArray(progress.moves)
      || progress.moves.some((m, i) => !intent.moves[i] || key(m) !== key(intent.moves[i])
        || m.recovery !== intent.moves[i].recovery)) {
      throw new Error(`invalid rollup progress: ${files.progressFile}`);
    }
    progress.complete = false;
    records.push({ intent, progress });
  }
  const root = join(repo, recoveryRoot);
  if (entry(root)) {
    privateDir(root);
    const owned = new Set(records.flatMap(({ intent }) => intent.moves.map((m) => m.recovery)));
    for (const name of readdirSync(root)) {
      if (!owned.has(join(recoveryRoot, name))) {
        throw new Error(`rollup recovery conflict: unclaimed capture: ${join(root, name)}`);
      }
    }
  }
  return records;
}

function finish(records, handoff, publish) {
  for (const { intent, progress } of records) {
    const marker = completion(intent.planFile);
    const staged = marker + ".ready";
    const value = { handoffFile: handoff.planFile };
    if (!entry(staged)) save(staged, value, publish);
    else if (!isDeepStrictEqual(readJson(staged), value)) throw new Error(`invalid rollup marker: ${staged}`);
    progress.complete = true;
    saveProgress({ intent, progress });
    publish(staged, marker);
  }
  return handoff;
}

function resumeHandoff(records, plan, path, publish) {
  const handoff = readJson(path);
  const hash = digest(readFileSync(path));
  const expected = new Set(records.map(({ intent }) => intent.planFile));
  const validSet = handoff.reconciledIntents?.every(({ planFile }) => expected.delete(planFile)
    || (dirname(planFile) === dirname(path) && readJson(completion(planFile)).handoffFile === path));
  const inventory = { ...plan, moves: handoff.moves, totals: { ...plan.totals, monthlyMoves: handoff.moves?.length },
    phase: "handoff", planFile: path, progressFile: handoff.progressFile, intentFile: handoff.intentFile,
    reconciledIntents: handoff.reconciledIntents };
  if (plan.moves.length || plan.conflicts.length || !validSet || expected.size || !isDeepStrictEqual(inventory, handoff)
    || records.some(({ progress }) => progress.handoffFile !== path || progress.handoffHash !== hash)) {
    throw new Error(`rollup recovery conflict: changed handoff or inventory: ${path} (see ${records[0].intent.progressFile})`);
  }
  checkPublication(records);
  return finish(records, handoff, publish);
}

function checkPublication(records) {
  for (const record of records) {
    const { intent, progress } = record;
    if (json(readJson(intent.planFile)) !== json(intent) || json(readJson(intent.progressFile)) !== json(progress)) {
      throw new Error(`rollup recovery conflict: changed evidence: ${intent.progressFile}`);
    }
    for (const [i, m] of intent.moves.entries()) {
      const seen = observe(intent, m);
      const expected = progress.moves[i].state === "moved" ? m.to : m.from;
      if (Object.keys(seen).length !== 1 || !matches(m, seen[expected])) {
        conflict(record, i, "locations changed before publication");
      }
    }
  }
}

export function apply(args, buildPlan, operations) {
  const { renameExclusive } = operations;
  const scanned = new Map();
  const plan = buildPlan(args, scanned);
  const dir = join(plan.repo, "docs.local", PLAN_DIR);
  const records = [];
  if (entry(dir)) {
    privateDir(dir);
    records.push(...openRecords(dir, plan.repo));
  }
  const eligible = new Set(scanned.keys());
  reconcile(records, eligible);
  if (plan.conflicts.length) throw new Error(`rollup conflict: ${plan.conflicts[0].to} exists`);
  for (const { intent, progress } of records) {
    const path = progress.handoffFile ?? intent.handoffFile;
    if (dirname(path) !== dir) throw new Error(`invalid handoff path: ${intent.progressFile}`);
    if (entry(path)) return resumeHandoff(records, plan, path, renameExclusive);
    if (entry(completion(intent.planFile) + ".ready")) {
      throw new Error(`rollup recovery conflict: missing handoff: ${intent.progressFile}`);
    }
  }
  if (!records.length && !plan.moves.length) return plan;
  let active = records[0];
  if (plan.moves.length) {
    if (!entry(dir)) privateDir(dir, true);
    active = makeIntent(plan, scanned, dir, renameExclusive);
    records.push(active);
    reconcile([active], eligible);
    for (const [i] of active.intent.moves.entries()) moveOne(active, i, operations);
  }

  // A public name can change during the inventory scan as well as the move.
  const current = buildPlan(plan);
  reconcile(records, eligible);
  if (current.conflicts.length || current.moves.length
    || records.some(({ progress }) => progress.moves.some((m) => m.state === "pending"))) {
    throw new Error(`rollup recovery conflict: inventory changed: ${active.intent.progressFile}`);
  }
  const { intent } = active;
  const handoff = { ...current, phase: "handoff", moves: plan.moves,
    intentFile: intent.planFile, progressFile: intent.progressFile, planFile: intent.handoffFile,
    reconciledIntents: records.map(({ intent: saved }) => ({ planFile: saved.planFile, progressFile: saved.progressFile })) };
  handoff.totals.monthlyMoves = plan.moves.length;
  const hash = digest(json(handoff));
  for (const record of records) {
    Object.assign(record.progress, { handoffFile: handoff.planFile, handoffHash: hash });
    saveProgress(record);
  }
  save(handoff.planFile, handoff, (from, to) => {
    checkPublication(records);
    renameExclusive(from, to);
  });
  return finish(records, handoff, renameExclusive);
}
