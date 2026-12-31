import {
  closeSync, fsyncSync, lstatSync, mkdirSync, openSync,
  readdirSync, readFileSync, renameSync, unlinkSync, writeFileSync,
} from "node:fs";
import { createHash, randomUUID } from "node:crypto";
import { dirname, join } from "node:path";

export const PLAN_DIR = "_drive-filing";
const recoveryRoot = "docs.local/" + PLAN_DIR + "/recovery";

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

function readJson(path) {
  try {
    const value = JSON.parse(readFileSync(path, "utf8"));
    if (Array.isArray(value.moves)) return value;
  } catch {}
  throw new Error(`Cannot read the rollup record ${path}. Move it outside docs.local if it is a cut-off rollup-plan file (nothing has moved yet), otherwise restore a readable copy, then retry --apply.`);
}

const encode = (value) => JSON.stringify(value, null, 2) + "\n";
const digest = (text) => createHash("sha256").update(text).digest("hex");

function save(path, value) {
  writeFileSync(path, encode(value), { flag: "wx", flush: true, mode: 0o600 });
}

function replaceRecord(path, value) {
  const staged = path + "." + randomUUID() + ".tmp";
  save(staged, value);
  renameSync(staged, path);
  syncDir(dirname(path));
}

function saveProgress({ intent, progress }) {
  replaceRecord(intent.progressFile, progress);
}

const sibling = (planFile, type) => planFile.replace(/rollup-plan-([^/]+)$/, `rollup-${type}-$1`);
const newId = (now) => now + "-" + randomUUID();
const slot = (id, i) => `${recoveryRoot}/${id}-${i}`;
const candidates = (m) => [m.from, m.to, m.recovery].filter(Boolean);
const key = (m) => JSON.stringify([m.from, m.to, m.identity]);
const matches = (m, obj) => obj && obj.identity === m.identity && (!m.kind || m.kind === obj.kind);

function makeIntent(plan, scanned, dir) {
  const id = newId(plan.now);
  const planFile = join(dir, `rollup-plan-${id}.json`);
  const moves = plan.moves.map((m, i) => {
    const info = scanned.get(m.from);
    if (info.kind === "other") throw new Error(`Move unsupported entry ${m.from} outside docs.local before retrying.`);
    return { ...m, ...info, ...(info.kind === "file" ? { recovery: slot(id, i) } : {}) };
  });
  const intent = { ...plan, phase: "intent", moveVersion: 2, moves, planFile,
    progressFile: sibling(planFile, "progress"), handoffFile: sibling(planFile, "handoff") };
  if (moves.some((m) => m.recovery)) mkdirSync(join(plan.repo, recoveryRoot), { recursive: true, mode: 0o700 });
  save(intent.planFile, intent);
  return { intent, progress: { planFile: intent.planFile, complete: false, moves: [] } };
}

function observe({ repo }, move) {
  return Object.fromEntries(candidates(move).map((p) => [p, entry(join(repo, p))]).filter(([, obj]) => obj));
}

function setState(record, index, state, seen, extra = {}) {
  const move = record.intent.moves[index];
  record.progress.moves[index] = { ...move, state, locations: Object.keys(seen), ...extra };
}

function conflict(record, index, reason, restore) {
  const { intent } = record;
  const m = intent.moves[index];
  const report = () => {
    const observed = observe(intent, m);
    setState(record, index, "conflict", observed, { observed, reason });
    saveProgress(record);
    return observed;
  };
  // Only the caller that just captured an unexpected regular file may
  // restore it. On interruption or a second save, leave the slot intact.
  let seen = report();
  if (restore && !seen[m.from] && matches(m, seen[m.to])
    && seen[m.recovery]?.kind === "file" && !matches(m, seen[m.recovery])) {
    try { restore(join(intent.repo, m.recovery), join(intent.repo, m.from)); }
    catch (error) { reason += ", restore failed: " + error.message; }
    seen = report();
  }
  const paths = Object.keys(seen);
  const action = paths.length ? `Move each version (${paths.join(", ")}) to a separate name outside docs.local`
    : "Recover a copy from backup outside docs.local";
  throw new Error(`Rollup recovery conflict for ${m.from} (${reason}). ${action}, move ${intent.planFile} and ${intent.progressFile} there too, copy your chosen version back to ${m.from} and retry --apply.`);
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
function reconcile(records, eligible, conflicts = [], operations) {
  const verified = new Set();
  for (const record of records) {
    const { intent, progress } = record;
    for (const [i, m] of intent.moves.entries()) {
      const previous = progress.moves[i];
      if (previous?.state === "conflict") conflict(record, i, previous.reason);
      if (!m.recovery) continue;
      const seen = observe(intent, m);
      if (seen[m.recovery]) {
        if (!["moving", "verified"].includes(previous?.state)) conflict(record, i, "occupied recovery slot");
        retireCapture(record, i);
      } else if (previous?.state === "moving" && matches(m, seen[m.from]) && matches(m, seen[m.to])) {
        // Only eligible pairs reach the scanner's collision list.
        const pair = conflicts.findIndex((c) => c.from === m.from && c.to === m.to);
        if (pair < 0) throw new Error(`Rollup held ${m.from} and ${m.to}. Resolve the hold that the dry run reports, then retry --apply.`);
        moveOne(record, i, operations, true);
        conflicts.splice(pair, 1);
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
      // Before v2 the organizer unlinked the source and recorded no capture.
      const needsProof = intent.moveVersion === 2 && seen[m.to]?.kind === "file";
      if (Object.keys(seen).length !== 1 || !(atSource || atTarget)
        || (atTarget && needsProof && !verified.has(key(m)))
        || (atSource && (verified.has(key(m)) || progress.moves[i]?.state === "moved"))) {
        conflict(record, i, "missing or conflicting move evidence");
      }
      if (atTarget) setState(record, i, "moved", seen, needsProof ? { captureVerified: true } : {});
      else if (eligible.has(m.from)) setState(record, i, "pending", seen);
      else setState(record, i, "not-moved", seen, { reason: "no longer eligible under current credential/safety checks" });
    }
    saveProgress(record);
  }
}

function moveOne(record, i, { renameExclusive, linkExclusive }, alreadyLinked = false) {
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
      if (!alreadyLinked) linkExclusive(from, to);
      if (!matches(move, entry(from)) || !matches(move, entry(to))) throw new Error("linked file changed");
      renameExclusive(from, join(intent.repo, move.recovery));
    }
  } catch (error) {
    const seen = observe(intent, move);
    if (matches(move, seen[move.from]) && !seen[move.recovery] && (!seen[move.to] || matches(move, seen[move.to]))) {
      setState(record, i, seen[move.to] ? "moving" : "pending", seen);
      saveProgress(record);
      throw new Error(`Could not move ${move.from} (${error.message}), fix the filesystem error and retry --apply.`);
    }
    conflict(record, i, error.message);
  }
  if (move.recovery) retireCapture(record, i, renameExclusive);
  const seen = observe(intent, move);
  if (Object.keys(seen).length !== 1 || !matches(move, seen[move.to])) conflict(record, i, "move changed");
  setState(record, i, "moved", seen, move.recovery ? { captureVerified: true } : {});
  saveProgress(record);
}

function openRecords(dir) {
  const records = [];
  for (const name of readdirSync(dir)) {
    const planFile = join(dir, name);
    const id = /^rollup-plan-(.+)\.json$/.exec(name)?.[1];
    if (!id || entry(sibling(planFile, "complete"))) continue;
    const path = sibling(planFile, "progress");
    const progress = entry(path) ? readJson(path) : { planFile, moves: [] };
    if (progress.complete && entry(sibling(planFile, "handoff"))) continue;
    const intent = readJson(planFile);
    if (intent.phase !== "intent") continue;
    // An interrupted move may be the only remaining copy of an edit.
    // Never retire a path other than this intent's own private duplicate.
    if (intent.moves.some((m, i) => m.recovery && m.recovery !== slot(id, i))) {
      throw new Error(`Invalid recovery location in ${planFile}. Restore the original record before retrying.`);
    }
    records.push({ intent, progress: { ...progress, complete: false } });
  }
  const root = join(dir, "recovery");
  if (entry(root)) {
    const owned = new Set(records.flatMap(({ intent }) => intent.moves.map((m) => m.recovery)));
    for (const name of readdirSync(root)) {
      if (!owned.has(join(recoveryRoot, name))) throw new Error(`A rollup recovery conflict left ${join(root, name)} without its record. Save it outside docs.local and restore the missing record before retrying.`);
    }
  }
  return records;
}

// A retry has no moves left, even when its inventory is identical. Check the
// post-move scan and the published bytes separately before reusing the list.
function published(dir, records, inventory) {
  const pending = records[0].progress.pendingHandoff;
  if (!pending || pending.inventory !== inventory
    || !records.every(({ progress }) => progress.pendingHandoff?.hash === pending.hash)
    || dirname(pending.path) !== dir || entry(pending.path)?.kind !== "file") return;
  const bytes = readFileSync(pending.path);
  if (digest(bytes) === pending.hash) return JSON.parse(bytes);
}

export function apply(args, buildPlan, operations) {
  const scanned = new Map();
  const plan = buildPlan(args, scanned);
  const dir = join(plan.repo, "docs.local", PLAN_DIR);
  const records = entry(dir) ? openRecords(dir) : [];
  reconcile(records, scanned, plan.conflicts, operations);
  // A clash that was already there is reported and stays put. The other notes still move.
  const known = new Set(plan.conflicts.map((c) => JSON.stringify([c.from, c.to])));
  if (!records.length && !plan.moves.length) return plan;
  let active = records[0];
  if (plan.moves.length) {
    mkdirSync(dir, { recursive: true, mode: 0o700 });
    active = makeIntent(plan, scanned, dir);
    records.push(active);
    reconcile([active], scanned);
    for (const [i] of active.intent.moves.entries()) moveOne(active, i, operations);
  }

  const current = buildPlan(plan);
  reconcile(records, scanned);
  if (current.conflicts.some((c) => !known.has(JSON.stringify([c.from, c.to]))) || current.moves.length
    || records.some(({ progress }) => progress.moves.some((m) => m.state === "pending"))) {
    throw new Error(`The inventory changed during rollup. Check ${active.intent.progressFile} and retry --apply after edits stop.`);
  }
  const { intent } = active;
  const inventory = digest(encode(current));
  let handoff = published(dir, records, inventory);
  if (!handoff) {
    const path = entry(intent.handoffFile) ? join(dir, `rollup-handoff-${newId(plan.now)}.json`) : intent.handoffFile;
    handoff = { ...current, phase: "handoff", moves: plan.moves,
      intentFile: intent.planFile, progressFile: intent.progressFile, planFile: path,
      reconciledIntents: records.map(({ intent: saved }) => ({ planFile: saved.planFile, progressFile: saved.progressFile })) };
    handoff.totals.monthlyMoves = plan.moves.length;
    const pendingHandoff = { path, inventory, hash: digest(encode(handoff)) };
    for (const record of records) {
      record.progress.pendingHandoff = pendingHandoff;
      saveProgress(record);
    }
    const staged = path + "." + randomUUID() + ".tmp";
    save(staged, handoff);
    operations.renameExclusive(staged, path);
  }
  // Each list covers the entire repo. Switch the one current pointer before
  // closing any intent, preserving older snapshots (including human edits).
  replaceRecord(join(dir, "rollup-current.json"), { handoffFile: handoff.planFile });
  for (const record of records) {
    delete record.progress.pendingHandoff;
    record.progress.complete = true;
    saveProgress(record);
    save(sibling(record.intent.planFile, "complete"), { handoffFile: handoff.planFile });
  }
  return handoff;
}
