#!/usr/bin/env node
// AIDEV-NOTE: Usage checks for a T3 schedule_task. schedule_task has NO provider or model field: a
// scheduled run takes the CALLER thread's modelSelection, else the project default (t3code
// packages/contracts/src/orchestratorMcp.ts OrchestratorMcpScheduleTaskInput;
// apps/server/src/mcp/OrchestratorMcpService.ts `parent?.thread.modelSelection ?? projectDefaultModelSelection`).
// So there are two checks, both in this file; /agent-routing § T3-native dispatch #11 calls them:
//   1. Schedule time, checkScheduleCaller (--caller): will the caller's own provider have usage at
//      fire time? schedule-now / schedule-after-reset (run_at) / refuse.
//   2. Fire time, pickScheduleProvider (candidates): inside the scheduled prompt, before its
//      delegate_task, pick a provider with usage and name a fallback.
// Signals:
//   - TokenLayer usage.json, Claude hub accounts: accounts[].{status, disabled,
//     five_hour.{used_pct,resets_at}, weekly.{used_pct,resets_at}, projected_weekly_empty_at}, stale.
//   - TokenLayer usage.json `vendors.<driver>` (codex, cursor, antigravity, kiro):
//     {pct, window, resets_at, observed_at, source, stale, windows[].{id, window, pct, resets_at}}.
//     Shape from TokenLayer drafts #173/#174/#183. A missing `vendors` key, a missing or null
//     driver, `pct: null` or `stale: true` is UNKNOWN, never "has room".
//   - T3 orchestrator_capabilities: providers[].{providerInstanceId, canRunChildTask, constraints}.
//   - --out <provider[/model]>@<reset ISO>: manual override only, for an exhaustion the lead knows
//     that usage.json does not show yet.
import { readFileSync } from 'node:fs';
import { pathToFileURL } from 'node:url';
import { loadConfig } from './ci/check-model-role-drift.mjs';
import { isModelRoleExpired } from './model-roles.mjs';

const RANK = { ok: 0, unknown: 1, exhausted: 2, unavailable: 3 };

function ms(value, name) {
  const t = typeof value === 'string' ? Date.parse(value) : NaN;
  if (!Number.isFinite(t)) throw new Error(`${name} must be an ISO time, got ${JSON.stringify(value)}`);
  return t;
}
const iso = t => new Date(t).toISOString();

/** Later of two block-until times; null means blocked with no known end. */
function latest(a, b) {
  if (a === undefined) return b;
  if (a === null || b === null) return null;
  return Math.max(a, b);
}

/** Account availability: ms/-Infinity = known reset/room, null = indefinite block, undefined = unknown usage. */
function accountFreeAt(account, atMs) {
  if (account.disabled === true) return null;
  if (account.status !== 'allowed' && account.status !== 'rejected') return undefined;
  const windows = [account.five_hour, account.weekly].filter(w => w && typeof w === 'object');
  const resets = windows.map(w => (w.resets_at ? Date.parse(w.resets_at) : null));
  let blocked; // undefined = not blocked
  const measured = windows.length === 2 && windows.every(w => Number.isFinite(w.used_pct));
  windows.forEach((w, i) => {
    if (typeof w.used_pct === 'number' && w.used_pct >= 100) blocked = latest(blocked, Number.isFinite(resets[i]) ? resets[i] : null);
  });
  // Without complete readings and a full window to explain rejection, wait for all resets.
  if (account.status === 'rejected' && (!measured || blocked === undefined)) {
    blocked = resets.some(r => r === null || !Number.isFinite(r)) || !resets.length ? null : Math.max(...resets);
  }
  const empty = account.projected_weekly_empty_at ? Date.parse(account.projected_weekly_empty_at) : NaN;
  const weeklyReset = account.weekly?.resets_at ? Date.parse(account.weekly.resets_at) : null;
  if (Number.isFinite(empty) && empty <= atMs) blocked = latest(blocked, Number.isFinite(weeklyReset) ? weeklyReset : null);
  if (blocked !== undefined) return blocked;
  // Room requires both windows to be measured; null/absent values are not zero usage.
  return measured ? -Infinity : undefined;
}

/** usage.json `vendors` driver -> the T3 provider instance ids its account serves. */
export const VENDOR_INSTANCES = {
  codex: ['codex', 'codex-worker'],
  antigravity: ['antigravity'],
  cursor: ['cursor'],
  kiro: ['kiro'],
};

/** One `vendors.<driver>` reading -> {state, resets_at?, reason?}. Fire-time checks happen in assess. */
function vendorEntry(driver, v) {
  if (!v || typeof v !== 'object') return { state: 'unknown', reason: `usage.json has no vendors.${driver}` };
  if (v.stale !== false) return { state: 'unknown', reason: `vendors.${driver} is stale` };
  const windows = (Array.isArray(v.windows) ? v.windows : []).filter(w => w && typeof w.pct === 'number');
  if (!windows.length && typeof v.pct === 'number') windows.push({ pct: v.pct, resets_at: v.resets_at });
  if (!windows.length) return { state: 'unknown', reason: `vendors.${driver} has no usage numbers` };
  const full = windows.filter(w => w.pct >= 100);
  if (!full.length) return { state: 'ok' };
  // Blocked until every full window has reset; a full window with no reset time blocks with no known end.
  const resets = full.map(w => (w.resets_at ? Date.parse(w.resets_at) : NaN));
  return { state: 'exhausted', resets_at: resets.every(Number.isFinite) ? iso(Math.max(...resets)) : null };
}

/** usage.json `vendors` -> { <instance id>: entry } for every known driver; absent drivers are unknown. */
export function usageFromVendors(usage) {
  const vendors = usage && typeof usage.vendors === 'object' ? usage.vendors : null;
  const out = {};
  for (const [driver, instances] of Object.entries(VENDOR_INSTANCES)) {
    const entry = vendors ? vendorEntry(driver, vendors[driver]) : { state: 'unknown', reason: 'usage.json has no vendors block' };
    for (const id of instances) out[id] = entry;
  }
  return out;
}

/** Claude hub accounts -> { claudeAgent: {state, resets_at?} } as of fire time `at`. */
function claudeFromAccounts(usage, atMs, provider) {
  if (!usage || usage.stale !== false || !Array.isArray(usage.accounts) || !usage.accounts.length) {
    return { [provider]: { state: 'unknown', reason: 'usage.json accounts are stale or empty' } };
  }
  const free = usage.accounts.map(a => accountFreeAt(a, atMs));
  if (free.some(t => t != null && t <= atMs)) return { [provider]: { state: 'ok' } };
  if (free.includes(undefined)) return { [provider]: { state: 'unknown', reason: 'usage.json contains unknown account usage' } };
  const known = free.filter(t => t !== null);
  return { [provider]: { state: 'exhausted', resets_at: known.length ? iso(Math.min(...known)) : null } };
}

/** TokenLayer usage.json -> usage map: Claude from accounts[], other providers from vendors. */
export function usageFromTokenlayer(usage, at, provider = 'claudeAgent') {
  const atMs = ms(at, 'at');
  return { ...usageFromVendors(usage), ...claudeFromAccounts(usage, atMs, provider) };
}

/** orchestrator_capabilities -> unavailable instances. It carries no usage numbers, so others get no entry. */
export function usageFromCapabilities(caps) {
  const out = {};
  for (const p of caps?.providers ?? []) {
    const constraints = Array.isArray(p.constraints) ? p.constraints : [];
    if (p.canRunChildTask === false || constraints.length) {
      out[p.providerInstanceId] = { state: 'unavailable', reason: constraints.join(' ') || 'cannot run child tasks' };
    }
  }
  return out;
}

/** Worst state wins; simultaneous exhaustions last until every block has reset. */
function combineEntry(prev, entry) {
  if (!prev || RANK[entry.state] > RANK[prev.state]) return entry;
  if (prev.state === 'exhausted' && entry.state === 'exhausted') {
    const reset = latest(prev.resets_at ? ms(prev.resets_at, 'resets_at') : null,
      entry.resets_at ? ms(entry.resets_at, 'resets_at') : null);
    return { ...prev, resets_at: reset === null ? null : iso(reset) };
  }
  return prev;
}

/** Merge usage maps, retaining all applicable exhaustion windows for each key. */
export function mergeUsage(...maps) {
  const out = {};
  for (const map of maps) {
    for (const [key, entry] of Object.entries(map ?? {})) {
      const prev = out[key];
      const combined = combineEntry(prev, entry);
      // An override can block a stale reading, but its expiry cannot refresh it.
      const unknown = [prev, entry].find(item => item?.state === 'unknown') ?? prev?.afterReset ?? entry.afterReset;
      out[key] = combined.state === 'exhausted' && unknown ? { ...combined, afterReset: unknown } : combined;
    }
  }
  return out;
}

/** Usable at `at`? Returns { usable, entry, verified }. A model-scoped key ("provider/model") counts too. */
function assess(usage, candidate, atMs) {
  const entries = [usage[candidate.provider], usage[`${candidate.provider}/${candidate.model}`]].filter(Boolean);
  if (!entries.length) return { usable: true, verified: false };
  // Expiry applies to each scope separately. An elapsed provider block cannot erase a
  // live model block, or turn an unknown model reading into verified room (and vice versa).
  const current = entries.map(entry => entry.state === 'exhausted' && entry.resets_at
    && ms(entry.resets_at, 'resets_at') <= atMs ? entry.afterReset ?? { state: 'ok' } : entry);
  const worst = current.reduce(combineEntry);
  if (worst.state === 'ok') return { usable: true, verified: true };
  if (worst.state === 'unknown') return { usable: true, verified: false, entry: worst };
  return { usable: false, entry: worst };
}

// AIDEV-NOTE: owner rulings 2026-12-01, 2026-12-16, 21 Dec 2026 and 23 Dec 2026 (/agent-routing § Antigravity
// (Neon/Gemini)): the Antigravity Gemini quota has six uses only. Eligibility is checked before usage, so a code review
// or recon cannot fall back to that quota if other providers are out (Codex r1 on #1454). The same six ids are
// `use_only` on gemini.judgment in model-roles.json. The fourth (the public websites design review) and the fifth (the
// hold-only third voice on a PR that matters) are Neon's alone: only a model listed in gemini.judgment's
// t3_delegate.models on Antigravity may take them, as pick or fallback, regardless of candidate order or usage. The
// sixth (a throwaway proof of a speed-up) is Neon's alone only among the Gemini models (Codex r1 on #1720): the normal
// builders (Codex, Claude, the Antigravity Claude pool) stay eligible picks and fallbacks for it.
export const ANTIGRAVITY_USES = ['orchestrator-shadow-seats', 'narration-scripts', 'tokenlayer-dashboard-ui-design', 'public-websites-design-review', 'pr-hold-third-voice', 'throwaway-speedup-proof'];
export const NEON_ONLY_USES = ['public-websites-design-review', 'pr-hold-third-voice'];
export const NEON_AMONG_GEMINI_USES = ['throwaway-speedup-proof'];

// AIDEV-NOTE: Codex r2 on #1671 (B2), owner ruling 21 Dec 2026: provider `antigravity` serves two pools. The
// Antigravity Gemini quota (the Gemini models of the gemini.* roles) is held to the six uses above. The Antigravity
// Claude pool (the Claude models of the claude.* roles) follows normal Claude routing, so it is eligible wherever a
// Claude model is, except a Neon-only use. Any other model on Antigravity is unknown and refused (fail closed).
/** model-roles.json -> the models each Antigravity pool may run: { gemini, claude, neon }. */
export function antigravityModels(config = loadConfig()) {
  const roles = Object.values(config.roles);
  return {
    gemini: [...new Set(roles.filter(r => r.t3_delegate?.provider === 'antigravity').flatMap(r => r.t3_delegate.models ?? []))],
    claude: [...new Set(roles.filter(r => r.t3_delegate?.provider === 'claudeAgent').map(r => r.model))],
    neon: config.roles['gemini.judgment'].t3_delegate.models,
  };
}

/** The vendor behind a candidate, for the other-vendor review rule: 'claude', 'codex' or undefined. */
function vendorOf(candidate, ag) {
  if (VENDOR_INSTANCES.codex.includes(candidate.provider)) return 'codex';
  if (candidate.provider === 'claudeAgent' || (candidate.provider === 'antigravity' && ag.claude.includes(candidate.model))) return 'claude';
}

/** A candidate that needs `use` before it can be checked: Cursor, or anything on Antigravity outside its Claude pool. */
function needsUse(candidate, ag) {
  if (candidate.provider === 'cursor') return true;
  return candidate.provider === 'antigravity' && !ag.claude.includes(candidate.model);
}

function ineligibleReason(candidate, use, atMs, grok, ag) {
  const builder = /^(claude|codex)-(.+-)?pr-(first-)?review(-|$)/.exec(use ?? '')?.[1];
  if (builder && builder === vendorOf(candidate, ag)) {
    return `${use} needs another vendor: ${candidate.provider} would review its own vendor's work`;
  }
  if (NEON_ONLY_USES.includes(use) && candidate.provider !== 'antigravity') {
    return `${use} is Gemini 4 Neon's alone (gemini.judgment on antigravity): ${candidate.provider} may not take it`;
  }
  if (candidate.provider === 'antigravity') {
    if (ag.claude.includes(candidate.model)) {
      if (NEON_ONLY_USES.includes(use)) {
        return `${use} is Gemini 4 Neon's alone: the Antigravity Claude pool (${candidate.model}) may not take it`;
      }
      return undefined; // the Antigravity Claude pool: normal Claude routing
    }
    if (!ag.gemini.includes(candidate.model)) {
      return `unknown Antigravity model ${candidate.model ?? '(none named)'}: only the Gemini models of the gemini.* roles (the Antigravity Gemini quota) or the Claude models of the claude.* roles (the Antigravity Claude pool) run there`;
    }
    if (!ANTIGRAVITY_USES.includes(use)) {
      return `the Antigravity Gemini quota is not for ${use}: its six uses are ${ANTIGRAVITY_USES.join(', ')} (owner rulings 2026-12-01, 2026-12-16, 21 Dec 2026 and 23 Dec 2026)`;
    }
    if (NEON_ONLY_USES.includes(use) && !ag.neon.includes(candidate.model)) {
      return `${use} is Gemini 4 Neon's alone: use a model from gemini.judgment (${ag.neon.join(', ')})`;
    }
    if (NEON_AMONG_GEMINI_USES.includes(use) && !ag.neon.includes(candidate.model)) {
      return `${use} is Neon's alone among the Gemini models: use a model from gemini.judgment (${ag.neon.join(', ')}) or a normal builder`;
    }
  } else if (candidate.provider === 'cursor') {
    if (!grok || candidate.model !== grok.model) return 'Cursor requires the configured Grok Build model';
    if (!grok.use_only.includes(use)) return `Grok Build is not for ${use}: its only uses are ${grok.use_only.join(', ')}`;
    if (isModelRoleExpired(grok, atMs)) return `the cursor.grok role expired at ${grok.expires_at}`;
  }
}

/**
 * Pick the first candidate (in preference order) with known usage at fire time `at`, plus the next
 * usable one as the fallback the scheduled brief must name. Candidates with unknown usage come after
 * every known-usable one; picking one sets `unverified: true` and a `reason` the caller must show.
 * `opts.use` names the work. Cursor candidates and Antigravity Gemini (or unknown) candidates require
 * it; every candidate is checked for eligibility before usage. A Claude model on Antigravity needs no
 * use (normal Claude routing) but never takes a Neon-only use; an unknown Antigravity model is refused.
 * Cursor also requires the configured Grok model, and refuses it past an expires_at if the role carries one.
 * For claude-non-core-pr-review-codex-out it does not look at Codex's usage: the lead checks that Codex is out.
 * A use that names a PR's builder (claude-…-pr-review, codex-…-pr-review) refuses that builder's own vendor.
 * `opts.config` replaces standards/model-roles.json for that role (tests).
 * None usable -> { ok: false, refusal, retry_after }.
 */
export function pickScheduleProvider(usage, candidates, at, opts = {}) {
  const atMs = ms(at, 'at');
  if (!Array.isArray(candidates) || !candidates.length) throw new Error('candidates must be a non-empty list');
  for (const c of candidates) {
    if (!c || typeof c.provider !== 'string' || !c.provider) throw new Error('every candidate needs a provider');
  }
  const { use } = opts;
  if (use !== undefined && (typeof use !== 'string' || !use)) throw new Error('use must be a non-empty string');
  const ag = candidates.some(c => c.provider === 'antigravity') || NEON_ONLY_USES.includes(use)
    ? antigravityModels() : { gemini: [], claude: [], neon: [] };
  const restricted = candidates.find(c => needsUse(c, ag));
  if (use === undefined && restricted) {
    if (restricted.provider === 'antigravity') {
      throw new Error(`an antigravity candidate needs a use (--use): the Antigravity Gemini quota has six uses only (${ANTIGRAVITY_USES.join(', ')})`);
    }
    throw new Error('a cursor candidate needs a use (--use)');
  }
  const grok = candidates.some(c => c.provider === 'cursor') ? (opts.config ?? loadConfig()).roles['cursor.grok'] : undefined;
  const neonModels = NEON_ONLY_USES.includes(use) ? ag.neon : undefined;
  const usable = [];
  const skipped = [];
  for (const c of candidates) {
    const reason = ineligibleReason(c, use, atMs, grok, ag);
    if (reason) {
      skipped.push({ ...c, state: 'ineligible', resets_at: null, reason });
      continue;
    }
    const a = assess(usage ?? {}, c, atMs);
    if (a.usable) usable.push({ c, verified: a.verified, why: a.entry?.state === 'unknown' ? a.entry.reason ?? 'usage unknown' : 'no usage signal' });
    else skipped.push({ ...c, state: a.entry.state, resets_at: a.entry.resets_at ?? null, reason: a.entry.reason });
  }
  if (!usable.length) {
    if (skipped.every(s => s.state === 'ineligible')) {
      const neon = neonModels?.length ? `; list a Gemini 4 Neon candidate (${neonModels.join(', ')})` : '';
      return {
        ok: false,
        refusal: `no eligible candidate for ${use}: ${[...new Set(skipped.map(s => s.reason))].join('; ')}${neon}`,
        retry_after: null,
        skipped,
      };
    }
    const resets = skipped.map(s => s.resets_at).filter(Boolean).map(r => ms(r, 'resets_at'));
    return {
      ok: false,
      refusal: `no candidate has usage at ${iso(atMs)}: schedule after retry_after, or add a provider that has usage`,
      retry_after: resets.length ? iso(Math.min(...resets)) : null,
      skipped,
    };
  }
  const ordered = [...usable.filter(u => u.verified), ...usable.filter(u => !u.verified)];
  const [first, second] = ordered;
  const result = { ok: true, pick: first.c, unverified: !first.verified, fallback: second ? second.c : null, skipped };
  if (!first.verified) result.reason = `unknown: ${first.why}; no candidate has known usage at ${iso(atMs)}`;
  return result;
}

/**
 * Schedule-time check. The scheduled run will use the CALLER's provider (T3 has no provider field),
 * so only the caller's usage at fire time matters here; other providers are chosen later, at fire
 * time, by pickScheduleProvider inside the scheduled prompt.
 * `usage` is raw TokenLayer usage.json (re-read at each later reset); `extra` is a merged usage map
 * from capabilities or --out. Returns {decision: 'schedule-now' | 'schedule-after-reset' | 'refuse'},
 * with run_at for schedule-after-reset and a reason for refuse (`unknown: ...` when usage is unknown,
 * which is never room).
 */
export function checkScheduleCaller(usage, caller, at, extra = {}) {
  if (!caller || typeof caller.provider !== 'string' || !caller.provider) throw new Error('caller needs a provider');
  const fireMs = ms(at, 'at');
  if (caller.provider === 'cursor') {
    return { decision: 'refuse', caller, at: iso(fireMs), reason: 'Grok Build runs only as a T3 child; schedule from an eligible caller' };
  }
  let atMs = fireMs;
  for (let hop = 0; hop < 8; hop++) {
    const map = mergeUsage(usageFromTokenlayer(usage, iso(atMs)), extra);
    const a = assess(map, caller, atMs);
    if (a.usable && a.verified) {
      return atMs === fireMs
        ? { decision: 'schedule-now', caller, at: iso(fireMs) }
        : { decision: 'schedule-after-reset', caller, at: iso(fireMs), run_at: iso(atMs),
          reason: `${caller.provider} is out of usage at ${iso(fireMs)}; it resets at ${iso(atMs)}` };
    }
    if (a.usable) {
      const why = a.entry?.reason ?? `no usage signal for ${caller.provider}`;
      return { decision: 'refuse', caller, at: iso(fireMs),
        reason: `unknown: ${why}; schedule from a thread whose provider has known usage at ${iso(atMs)}` };
    }
    const next = a.entry.resets_at ? ms(a.entry.resets_at, 'resets_at') : NaN;
    if (!Number.isFinite(next) || next <= atMs) {
      return { decision: 'refuse', caller, at: iso(fireMs),
        reason: `${caller.provider} is ${a.entry.state} at ${iso(atMs)} with no known reset${a.entry.reason ? ` (${a.entry.reason})` : ''}; schedule from a thread whose provider has usage then` };
    }
    atMs = next;
  }
  return { decision: 'refuse', caller, at: iso(fireMs), reason: `${caller.provider} keeps hitting limits after ${iso(atMs)}` };
}

function parseArgs(argv) {
  const opts = { candidates: [], out: [] };
  for (let i = 0; i < argv.length; i++) {
    const arg = argv[i];
    if (['--at', '--usage', '--capabilities', '--out', '--caller', '--use'].includes(arg)) {
      const value = argv[++i];
      if (value === undefined) throw new Error(`${arg} needs a value`);
      if (arg === '--out') opts.out.push(value);
      else opts[arg.slice(2)] = value;
    } else if (arg.startsWith('--')) {
      throw new Error(`unknown flag ${arg}`);
    } else {
      const [provider, ...model] = arg.split(':');
      opts.candidates.push({ provider, model: model.join(':') || undefined });
    }
  }
  if (!opts.at) throw new Error('--at <ISO fire time> is required');
  if (opts.caller && opts.candidates.length) throw new Error('--caller (schedule-time check) takes no candidates');
  return opts;
}

function main(argv) {
  const opts = parseArgs(argv);
  const maps = [];
  const raw = opts.usage ? JSON.parse(readFileSync(opts.usage, 'utf8')) : null;
  if (raw && !opts.caller) maps.push(usageFromTokenlayer(raw, opts.at));
  if (opts.capabilities) maps.push(usageFromCapabilities(JSON.parse(readFileSync(opts.capabilities, 'utf8'))));
  for (const spec of opts.out) {
    const at = spec.lastIndexOf('@');
    if (at <= 0) throw new Error(`--out wants <provider[/model]>@<reset ISO>, got ${spec}`);
    maps.push({ [spec.slice(0, at)]: { state: 'exhausted', resets_at: iso(ms(spec.slice(at + 1), '--out reset')) } });
  }
  if (opts.caller) {
    const [provider, ...model] = opts.caller.split(':');
    const result = checkScheduleCaller(raw, { provider, model: model.join(':') || undefined }, opts.at, mergeUsage(...maps));
    process.stdout.write(`${JSON.stringify(result, null, 2)}\n`);
    return result.decision === 'refuse' ? 3 : 0;
  }
  const result = pickScheduleProvider(mergeUsage(...maps), opts.candidates, opts.at, { use: opts.use });
  process.stdout.write(`${JSON.stringify(result, null, 2)}\n`);
  return result.ok ? 0 : 3;
}

if (import.meta.url === pathToFileURL(process.argv[1] ?? '').href) {
  try {
    process.exitCode = main(process.argv.slice(2));
  } catch (err) {
    process.stderr.write(`schedule-provider: ${err.message}\n`);
    process.exitCode = 2;
  }
}
