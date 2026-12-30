import assert from 'node:assert/strict';
import { test } from 'node:test';
import { spawnSync } from 'node:child_process';
import { mkdirSync, mkdtempSync, readFileSync, rmSync, writeFileSync } from 'node:fs';
import { join } from 'node:path';
import {
  pickScheduleProvider,
  usageFromCapabilities,
  usageFromTokenlayer,
  mergeUsage,
} from '../schedule-provider.mjs';

// AIDEV-NOTE: A scheduled task must not sit on a provider that is out of usage at fire time.
// Fixtures follow the SHAPE of TokenLayer's usage.json (src/usage/snapshot.ts + projection.ts)
// and of T3's orchestrator_capabilities; every value here is invented.
const root = new URL('../../', import.meta.url).pathname;
const NOW = '2026-11-19T10:00:00.000Z';
const FIRE = '2026-11-19T20:00:00.000Z';
const codex = { provider: 'codex-worker', model: 'gpt-6.1-sol' };
const opus = { provider: 'claudeAgent', model: 'claude-opus-5-5' };
const flash = { provider: 'antigravity', model: 'gemini-3.8-flash' };
// Antigravity candidates need one of its six uses (owner rulings 2026-12-01, 2026-12-16, 21 Dec 2026 and 23 Dec 2026); usage tests use narration.
const NARRATION = { use: 'narration-scripts' };

function account(over = {}) {
  return {
    label: 'a1b2c3d4e5f60718', active: true, status: 'allowed', priority: 0, disabled: false,
    five_hour: { used_pct: 20, resets_at: '2026-11-19T12:00:00.000Z' },
    weekly: { used_pct: 40, resets_at: '2026-11-22T00:00:00.000Z' },
    burn_weekly_pct_per_hour: 0.5, projected_weekly_empty_at: null,
    ...over,
  };
}
const tokenlayer = accounts => ({ generated_at: NOW, source: 'cliproxy-hub', stale: false, accounts });

test('an exhausted provider is skipped; the next usable candidates become pick and fallback', () => {
  const usage = { 'codex-worker': { state: 'exhausted', resets_at: '2026-11-20T00:00:00.000Z' } };
  const r = pickScheduleProvider(usage, [codex, opus, flash], FIRE, NARRATION);
  assert.equal(r.ok, true);
  assert.deepEqual(r.pick, opus);
  assert.deepEqual(r.fallback, flash);
  assert.deepEqual(r.skipped.map(s => s.provider), ['codex-worker']);
});

test('a provider that resets before fire time is allowed', () => {
  const usage = { 'codex-worker': { state: 'exhausted', resets_at: '2026-11-19T18:00:00.000Z' } };
  const r = pickScheduleProvider(usage, [codex, opus], FIRE);
  assert.equal(r.ok, true);
  assert.deepEqual(r.pick, codex);
});

test('an exhausted provider with no known reset is never picked', () => {
  const r = pickScheduleProvider({ 'codex-worker': { state: 'exhausted', resets_at: null } }, [codex], FIRE);
  assert.equal(r.ok, false);
  assert.equal(r.retry_after, null);
});

test('none available is an explicit refusal naming the earliest reset, never a silent pick', () => {
  const usage = {
    'codex-worker': { state: 'exhausted', resets_at: '2026-11-20T02:00:00.000Z' },
    claudeAgent: { state: 'exhausted', resets_at: '2026-11-19T23:00:00.000Z' },
    antigravity: { state: 'unavailable', reason: 'Provider instance is disabled.' },
  };
  const r = pickScheduleProvider(usage, [codex, opus, flash], FIRE, NARRATION);
  assert.equal(r.ok, false);
  assert.equal(r.pick, undefined);
  assert.equal(r.retry_after, '2026-11-19T23:00:00.000Z');
  assert.match(r.refusal, /no candidate/);
  assert.equal(r.skipped.length, 3);
});

test('no fallback left is reported as null, so the brief must say so', () => {
  const r = pickScheduleProvider({ claudeAgent: { state: 'exhausted', resets_at: null } }, [codex, opus], FIRE);
  assert.deepEqual(r.pick, codex);
  assert.equal(r.fallback, null);
});

test('a provider with no usage signal is picked only as unverified', () => {
  const r = pickScheduleProvider({}, [codex], FIRE);
  assert.equal(r.ok, true);
  assert.equal(r.unverified, true);
  const known = pickScheduleProvider({ 'codex-worker': { state: 'ok' } }, [codex], FIRE);
  assert.equal(known.unverified, false);
});

test('a model-scoped exhaustion skips only that model on that provider', () => {
  const usage = { 'antigravity/claude-opus-5-5': { state: 'exhausted', resets_at: null } };
  const agOpus = { provider: 'antigravity', model: 'claude-opus-5-5' };
  assert.deepEqual(pickScheduleProvider(usage, [agOpus, flash], FIRE, NARRATION).pick, flash);
});

test('invalid input throws instead of guessing', () => {
  assert.throws(() => pickScheduleProvider({}, [], FIRE), /candidates/);
  assert.throws(() => pickScheduleProvider({}, [codex], 'tomorrow'), /at/);
  assert.throws(() => pickScheduleProvider({}, [{ model: 'x' }], FIRE), /provider/);
});

test('tokenlayer: one healthy account keeps claudeAgent ok', () => {
  const u = usageFromTokenlayer(tokenlayer([account({ status: 'rejected' }), account()]), FIRE);
  assert.equal(u.claudeAgent.state, 'ok');
});

test('tokenlayer: a full weekly window is exhausted until it resets', () => {
  const full = account({ weekly: { used_pct: 100, resets_at: '2026-11-22T00:00:00.000Z' } });
  assert.deepEqual(usageFromTokenlayer(tokenlayer([full]), FIRE).claudeAgent,
    { state: 'exhausted', resets_at: '2026-11-22T00:00:00.000Z' });
  assert.equal(usageFromTokenlayer(tokenlayer([full]), '2026-11-22T01:00:00.000Z').claudeAgent.state, 'ok');
});

test('tokenlayer: a window projected to empty before fire time counts as exhausted at fire time', () => {
  const burning = account({ projected_weekly_empty_at: '2026-11-19T15:00:00.000Z' });
  assert.deepEqual(usageFromTokenlayer(tokenlayer([burning]), FIRE).claudeAgent,
    { state: 'exhausted', resets_at: '2026-11-22T00:00:00.000Z' });
  assert.equal(usageFromTokenlayer(tokenlayer([burning]), '2026-11-19T14:00:00.000Z').claudeAgent.state, 'ok');
});

test('tokenlayer: rejected and disabled accounts give the earliest reset across accounts', () => {
  const rejected = account({ status: 'rejected', five_hour: { used_pct: 100, resets_at: '2026-11-19T21:00:00.000Z' } });
  const disabled = account({ disabled: true });
  const slower = account({ status: 'rejected', weekly: { used_pct: 100, resets_at: '2026-11-20T00:00:00.000Z' } });
  assert.deepEqual(usageFromTokenlayer(tokenlayer([slower, rejected, disabled]), FIRE).claudeAgent,
    { state: 'exhausted', resets_at: rejected.five_hour.resets_at });
});

test('tokenlayer: stale or empty usage is unknown, never ok', () => {
  assert.equal(usageFromTokenlayer({ ...tokenlayer([account()]), stale: true }, FIRE).claudeAgent.state, 'unknown');
  assert.equal(usageFromTokenlayer(tokenlayer([]), FIRE).claudeAgent.state, 'unknown');
});

test('capabilities: a constrained or disabled instance is unavailable, others carry no claim', () => {
  const caps = { providers: [
    { providerInstanceId: 'codex-worker', canRunChildTask: true, constraints: [] },
    { providerInstanceId: 'kiro', canRunChildTask: false, constraints: ['Provider is not authenticated.'] },
  ] };
  assert.deepEqual(usageFromCapabilities(caps), { kiro: { state: 'unavailable', reason: 'Provider is not authenticated.' } });
});

test('merge keeps the worst state for a key', () => {
  const merged = mergeUsage({ claudeAgent: { state: 'ok' } }, { claudeAgent: { state: 'exhausted', resets_at: null } });
  assert.equal(merged.claudeAgent.state, 'exhausted');
});

test('CLI prints a pick or exits 3 with a refusal', () => {
  mkdirSync(join(root, 'docs.local/w255'), { recursive: true });
  const dir = mkdtempSync(join(root, 'docs.local/w255/cli-'));
  try {
    const usagePath = join(dir, 'usage.json');
    writeFileSync(usagePath, JSON.stringify(tokenlayer([account({ weekly: { used_pct: 100, resets_at: '2026-11-22T00:00:00.000Z' } })])));
    const cli = join(root, 'scripts/schedule-provider.mjs');
    const ok = spawnSync('node', [cli, '--at', FIRE, '--usage', usagePath, '--out', 'codex-worker@2026-11-20T02:00:00Z',
      '--use', 'narration-scripts',
      'codex-worker:gpt-6.1-sol', 'claudeAgent:claude-opus-5-5', 'antigravity:gemini-3.8-flash'], { encoding: 'utf8' });
    assert.equal(ok.status, 0, ok.stderr);
    assert.deepEqual(JSON.parse(ok.stdout).pick, flash);
    // The same exhaustion for a review: Antigravity is ineligible before usage, so nothing is picked (exit 3).
    const review = spawnSync('node', [cli, '--at', FIRE, '--usage', usagePath, '--out', 'codex-worker@2026-11-20T02:00:00Z',
      '--use', 'review',
      'codex-worker:gpt-6.1-sol', 'claudeAgent:claude-opus-5-5', 'antigravity:gemini-3.8-flash'], { encoding: 'utf8' });
    assert.equal(review.status, 3, review.stdout + review.stderr);
    const refused = JSON.parse(review.stdout);
    assert.equal(refused.pick, undefined);
    assert.deepEqual(refused.skipped.find(s => s.provider === 'antigravity').state, 'ineligible');
    const bare = spawnSync('node', [cli, '--at', FIRE, 'codex-worker:gpt-6.1-sol', 'antigravity:gemini-3.8-flash'], { encoding: 'utf8' });
    assert.equal(bare.status, 2);
    assert.match(bare.stderr, /antigravity candidate needs a use/);
    const none = spawnSync('node', [cli, '--at', FIRE, '--usage', usagePath, '--out', 'codex-worker@2026-11-20T02:00:00Z',
      'codex-worker:gpt-6.1-sol', 'claudeAgent:claude-opus-5-5'], { encoding: 'utf8' });
    assert.equal(none.status, 3);
    assert.equal(JSON.parse(none.stdout).retry_after, '2026-11-20T02:00:00.000Z');
  } finally {
    rmSync(dir, { recursive: true, force: true });
  }
});

// AIDEV-NOTE: `vendors` shape follows TokenLayer drafts #173/#174/#183 (src/usage/vendors.ts); values invented.
function vendor(over = {}) {
  return {
    pct: 40, window: '7d', resets_at: '2026-11-22T00:00:00.000Z', observed_at: NOW,
    source: 't3-cache:codex', stale: false,
    windows: [
      { id: 'primary', window: '7d', pct: 40, resets_at: '2026-11-22T00:00:00.000Z' },
      { id: 'secondary', window: '5h', pct: 10, resets_at: '2026-11-19T13:00:00.000Z' },
    ],
    ...over,
  };
}
const fullCodex = resetsAt => vendor({ pct: 100, resets_at: resetsAt, windows: [
  { id: 'primary', window: '7d', pct: 100, resets_at: resetsAt },
  { id: 'secondary', window: '5h', pct: 10, resets_at: '2026-11-19T13:00:00.000Z' },
] });
const withVendors = vendors => ({ ...tokenlayer([account()]), vendors });
const pickFrom = (usage, candidates, at = FIRE) => pickScheduleProvider(usageFromTokenlayer(usage, at), candidates, at, NARRATION);

// AIDEV-NOTE: Codex r1 on #1454: with Codex out and Antigravity available, the usage-only selector picked
// Antigravity for any work. Eligibility now runs first: Antigravity serves only its six uses.
test('eligibility: with Codex out and Antigravity available, a review is never routed to Gemini', () => {
  const usage = withVendors({ codex: fullCodex('2026-11-20T00:02:00.000Z'), antigravity: vendor({ source: 't3-cache:antigravity' }) });
  const only = pickScheduleProvider(usageFromTokenlayer(usage, FIRE), [codex, flash], FIRE, { use: 'review' });
  assert.equal(only.ok, false);
  assert.equal(only.pick, undefined);
  assert.deepEqual(only.skipped.map(s => [s.provider, s.state]), [['codex-worker', 'exhausted'], ['antigravity', 'ineligible']]);
  const withClaude = pickScheduleProvider(usageFromTokenlayer(usage, FIRE), [codex, opus, flash], FIRE, { use: 'recon' });
  assert.deepEqual(withClaude.pick, opus);
  assert.equal(withClaude.fallback, null, 'Antigravity is never the fallback for recon');
});

test('eligibility: each of the six uses may pick Antigravity; any other use or a missing use may not', () => {
  const usage = { 'codex-worker': { state: 'exhausted', resets_at: null }, antigravity: { state: 'ok' } };
  const shared = sp.ANTIGRAVITY_USES.filter(use => !sp.NEON_ONLY_USES.includes(use) && !sp.NEON_AMONG_GEMINI_USES.includes(use));
  assert.equal(shared.length, 3);
  for (const use of shared) assert.deepEqual(pickScheduleProvider(usage, [codex, flash], FIRE, { use }).pick, flash, use);
  // Owner ruling 2026-12-16: the public websites design review is Neon's alone; Flash is skipped, Neon is picked.
  const neon = { provider: 'antigravity', model: 'gemini-4-neon' };
  const design = pickScheduleProvider(usage, [codex, flash, neon], FIRE, { use: 'public-websites-design-review' });
  assert.deepEqual(design.pick, neon);
  assert.equal(design.fallback, null, 'Flash is never the fallback for the design review');
  assert.deepEqual(design.skipped.map(s => [s.model, s.state]), [['gpt-6.1-sol', 'ineligible'], ['gemini-3.8-flash', 'ineligible']]);
  assert.match(design.skipped[1].reason, /Neon's alone/);
  assert.equal(pickScheduleProvider(usage, [codex, flash], FIRE, { use: 'public-websites-design-review' }).ok, false);
  // Owner ruling 21 Dec 2026: the hold-only third voice is Neon's alone too.
  const hold = pickScheduleProvider(usage, [codex, flash, neon], FIRE, { use: 'pr-hold-third-voice' });
  assert.deepEqual(hold.pick, neon);
  assert.equal(hold.fallback, null, 'Flash is never the fallback for the hold');
  assert.match(hold.skipped[1].reason, /Neon's alone/);
  assert.equal(pickScheduleProvider(usage, [codex, flash], FIRE, { use: 'pr-hold-third-voice' }).ok, false);
  // Owner ruling, 23 Dec 2026: the throwaway speed-up proof is Neon's alone too.
  const proof = pickScheduleProvider(usage, [codex, flash, neon], FIRE, { use: 'throwaway-speedup-proof' });
  assert.deepEqual(proof.pick, neon);
  assert.equal(proof.fallback, null, 'Flash is never the fallback for the proof');
  assert.match(proof.skipped[1].reason, /Neon's alone/);
  assert.equal(pickScheduleProvider(usage, [codex, flash], FIRE, { use: 'throwaway-speedup-proof' }).ok, false);
  // None of the design review, the hold or the proof makes Antigravity a candidate for a code review or a real build.
  for (const use of ['review', 'core-pr-review', 'codex-non-core-pr-review', 'codex-core-pr-first-review', 'build']) assert.equal(pickScheduleProvider(usage, [codex, neon], FIRE, { use }).ok, false, use);
  for (const use of ['review', 'build', 'council', 'lead', 'gather', 'recon']) {
    assert.equal(pickScheduleProvider(usage, [codex, flash], FIRE, { use }).ok, false, use);
  }
  assert.throws(() => pickScheduleProvider(usage, [codex, flash], FIRE), /antigravity candidate needs a use/);
  assert.deepEqual(pickScheduleProvider({}, [codex], FIRE).pick, codex, 'no Antigravity candidate needs no use');
  assert.deepEqual(sp.ANTIGRAVITY_USES, JSON.parse(readFileSync(join(root, 'standards/model-roles.json'), 'utf8')).roles['gemini.judgment'].use_only);
});

// Codex r1 on #1720 (BLOCKING 1): the throwaway speed-up proof is Neon's alone only among the Gemini models. With
// healthy Codex and Claude candidates the normal builders are the pick and the fallback; a non-Neon Gemini is refused.
test('eligibility: the throwaway proof keeps the normal builders as picks and fallbacks; only Neon among Gemini', () => {
  const neon = { provider: 'antigravity', model: 'gemini-4-neon' };
  const agOpus = { provider: 'antigravity', model: 'claude-opus-5-5' };
  const healthy = { 'codex-worker': { state: 'ok' }, claudeAgent: { state: 'ok' }, antigravity: { state: 'ok' } };
  const use = 'throwaway-speedup-proof';
  const normal = pickScheduleProvider(healthy, [codex, opus], FIRE, { use });
  assert.equal(normal.ok, true, 'healthy Codex and Claude may take a proof');
  assert.deepEqual(normal.pick, codex);
  assert.deepEqual(normal.fallback, opus);
  assert.deepEqual(normal.skipped, []);
  assert.deepEqual(pickScheduleProvider(healthy, [opus, agOpus], FIRE, { use }).fallback, agOpus, 'the Antigravity Claude pool is a normal builder');
  const mixed = pickScheduleProvider(healthy, [flash, codex, neon], FIRE, { use });
  assert.deepEqual(mixed.pick, codex);
  assert.deepEqual(mixed.fallback, neon);
  assert.deepEqual(mixed.skipped.map(s => [s.model, s.state]), [['gemini-3.8-flash', 'ineligible']]);
  assert.match(mixed.skipped[0].reason, /Neon's alone among the Gemini models/);
  assert.equal(pickScheduleProvider(healthy, [flash], FIRE, { use }).ok, false, 'Flash alone is refused');
  assert.deepEqual(sp.NEON_AMONG_GEMINI_USES, [use]);
  assert.ok(!sp.NEON_ONLY_USES.includes(use), 'uses 4 and 5 stay exclusive; use 6 is not');
  assert.deepEqual(sp.NEON_ONLY_USES, ['public-websites-design-review', 'pr-hold-third-voice']);
});

// Check each Neon-only use before ranking, regardless of candidate usage or order.
for (const use of sp.NEON_ONLY_USES) {
  test(`eligibility: only a Neon model can take ${use}`, () => {
    const neon = { provider: 'antigravity', model: 'gemini-4-neon' };
    const healthy = { 'codex-worker': { state: 'ok' }, claudeAgent: { state: 'ok' }, antigravity: { state: 'ok' } };
    for (const alone of [codex, opus]) {
      const r = pickScheduleProvider(healthy, [alone], FIRE, { use });
      assert.equal(r.ok, false, `${alone.provider} alone, healthy, must be refused`);
      assert.equal(r.pick, undefined);
      assert.deepEqual(r.skipped.map(s => s.state), ['ineligible']);
      assert.match(r.refusal, new RegExp(`no eligible candidate for ${use}`));
      assert.match(r.refusal, /Gemini 4 Neon/);
    }
    for (const order of [[neon, codex], [codex, neon], [opus, neon, codex]]) {
      const r = pickScheduleProvider(healthy, order, FIRE, { use });
      assert.deepEqual(r.pick, neon, 'only Neon can win');
      assert.equal(r.fallback, null, 'Codex or Claude is never the fallback for a Neon-only use');
      assert.ok(r.skipped.every(s => s.state === 'ineligible' && s.provider !== 'antigravity'));
    }
    // Unknown usage: a non-Neon candidate stays ineligible, and a Neon pick with unknown usage says so.
    const unknown = { antigravity: { state: 'unknown', reason: 'stale' } };
    const u = pickScheduleProvider(unknown, [codex, neon], FIRE, { use });
    assert.deepEqual(u.pick, neon);
    assert.equal(u.unverified, true);
    assert.equal(u.fallback, null);
    assert.equal(pickScheduleProvider(unknown, [codex, opus], FIRE, { use }).ok, false);
    // No Neon in the list: refused, naming why, even when every candidate has room.
    const none = pickScheduleProvider(healthy, [codex, opus, flash], FIRE, { use });
    assert.equal(none.ok, false);
    assert.equal(none.retry_after, null);
    assert.match(none.refusal, new RegExp(`no eligible candidate for ${use}`));
  });
}

test('Codex remains eligible for other work', () => {
  const healthy = { 'codex-worker': { state: 'ok' }, claudeAgent: { state: 'ok' }, antigravity: { state: 'ok' } };
  assert.deepEqual(pickScheduleProvider(healthy, [codex, opus], FIRE, { use: 'review' }).pick, codex);
  assert.deepEqual(pickScheduleProvider(healthy, [codex], FIRE).pick, codex);
});

// AIDEV-NOTE: Codex r2 on #1671 (B2), owner ruling 21 Dec 2026: the five-use gate applies to the Antigravity
// Gemini quota. The Antigravity Claude pool follows normal Claude routing, never takes a Neon-only use, and an
// Antigravity model that is neither a known Gemini nor a known Claude model is refused (fail closed).
test('eligibility: the Antigravity Claude pool follows normal Claude routing; unknown Antigravity models fail closed', () => {
  const agOpus = { provider: 'antigravity', model: 'claude-opus-5-5' };
  const neon = { provider: 'antigravity', model: 'gemini-4-neon' };
  const healthy = { 'codex-worker': { state: 'ok' }, claudeAgent: { state: 'ok' }, antigravity: { state: 'ok' } };
  // The reviewer's command: Claude work outside the six uses runs on the Antigravity Claude pool.
  const cli = spawnSync('node', [join(root, 'scripts/schedule-provider.mjs'), '--at', '2026-12-21T10:00:00Z',
    '--use', 'skill-text-edits', 'antigravity:claude-opus-5-5'], { encoding: 'utf8' });
  assert.equal(cli.status, 0, cli.stdout + cli.stderr);
  assert.deepEqual(JSON.parse(cli.stdout).pick, agOpus);
  // Eligible wherever a Claude model is, with or without a use, as pick or fallback.
  for (const use of ['skill-text-edits', 'review', 'build', 'recon', 'narration-scripts', undefined]) {
    const r = pickScheduleProvider(healthy, [agOpus], FIRE, { use });
    assert.deepEqual(r.pick, agOpus, String(use));
  }
  const outCodex = { ...healthy, 'codex-worker': { state: 'exhausted', resets_at: null } };
  assert.deepEqual(pickScheduleProvider(outCodex, [codex, agOpus], FIRE, { use: 'review' }).pick, agOpus);
  assert.deepEqual(pickScheduleProvider(healthy, [codex, agOpus], FIRE, { use: 'build' }).fallback, agOpus);
  // Never a Neon-only use: alone it is refused; beside Neon, Neon wins and the pool is not the fallback.
  for (const use of sp.NEON_ONLY_USES) {
    const alone = pickScheduleProvider(healthy, [agOpus], FIRE, { use });
    assert.equal(alone.ok, false, use);
    assert.match(alone.skipped[0].reason, /Antigravity Claude pool/);
    const beside = pickScheduleProvider(healthy, [agOpus, neon], FIRE, { use });
    assert.deepEqual(beside.pick, neon, use);
    assert.equal(beside.fallback, null, use);
  }
  // An Antigravity model that is neither a known Gemini nor a known Claude model is refused, for any use.
  for (const unknownModel of [{ provider: 'antigravity', model: 'gemini-9-unlisted' }, { provider: 'antigravity', model: 'claude-unlisted' }, { provider: 'antigravity' }]) {
    for (const use of ['narration-scripts', 'skill-text-edits']) {
      const r = pickScheduleProvider(healthy, [unknownModel], FIRE, { use });
      assert.equal(r.ok, false, `${unknownModel.model} ${use}`);
      assert.match(r.skipped[0].reason, /unknown Antigravity model/);
    }
    assert.throws(() => pickScheduleProvider(healthy, [unknownModel], FIRE), /antigravity candidate needs a use/);
  }
  // The Gemini quota is unchanged: Neon and Flash are still refused outside their uses.
  for (const gemini of [neon, flash]) {
    for (const use of ['skill-text-edits', 'review', 'build', 'recon']) {
      const r = pickScheduleProvider(healthy, [gemini], FIRE, { use });
      assert.equal(r.ok, false, `${gemini.model} ${use}`);
      assert.match(r.skipped[0].reason, /the Antigravity Gemini quota is not for/);
    }
    assert.throws(() => pickScheduleProvider(healthy, [gemini], FIRE), /antigravity candidate needs a use/);
  }
  // The pools come from model-roles.json, not a list in this file.
  const ag = sp.antigravityModels();
  assert.ok(ag.claude.includes('claude-opus-5-5') && ag.gemini.includes('gemini-4-neon') && ag.gemini.includes('gemini-3.8-flash'));
  assert.ok(!ag.gemini.some(m => ag.claude.includes(m)), 'the two pools never share a model');
});

const grok = { provider: 'cursor', model: 'grok-4.7' };

test('Grok is never the scheduled pick or fallback for an unlisted use, a Claude-built core PR or the required core review', () => {
  const usage = { cursor: { state: 'ok' }, claudeAgent: { state: 'ok' } };
  for (const use of ['core-pr-review', 'non-core-pr-review', 'review', 'security-scan', 'narration-scripts']) {
    const result = pickScheduleProvider(usage, [grok, opus], FIRE, { use });
    assert.deepEqual(result.pick, opus, use);
    assert.equal(result.fallback, null, use);
    assert.equal(result.skipped[0].state, 'ineligible', use);
    assert.match(result.skipped[0].reason, /its only uses are codex-non-core-pr-review, codex-core-pr-first-review, claude-non-core-pr-review-codex-out$/, use);
  }
  assert.throws(() => pickScheduleProvider(usage, [grok], FIRE), /cursor candidate needs a use/);
});

test('a Claude-built PR is never handed to a Claude reviewer: it waits for Codex', () => {
  const astra = { provider: 'codex', model: 'gpt-6.3-astra' };
  const pool = { provider: 'antigravity', model: 'claude-opus-5-5' };
  const codexOut = { cursor: { state: 'ok' }, claudeAgent: { state: 'ok' }, antigravity: { state: 'ok' }, codex: { state: 'exhausted', resets_at: null } };
  for (const use of ['claude-pr-review', 'claude-non-core-pr-review', 'claude-core-pr-review', 'claude-core-pr-review-codex-out']) {
    const waits = pickScheduleProvider(codexOut, [grok, opus, pool, astra], FIRE, { use });
    assert.equal(waits.ok, false, use);
    assert.deepEqual(waits.skipped.map(s => s.state), ['ineligible', 'ineligible', 'ineligible', 'exhausted'], use);
    const back = pickScheduleProvider({ ...codexOut, codex: { state: 'ok' } }, [opus, pool, astra], FIRE, { use });
    assert.deepEqual([back.pick, back.fallback], [astra, null], use);
  }
  const grokOnly = pickScheduleProvider(codexOut, [opus, grok], FIRE, { use: 'claude-non-core-pr-review-codex-out' });
  assert.deepEqual([grokOnly.pick, grokOnly.fallback], [grok, null]);
});

test('a Codex-built PR is never handed to a Codex reviewer', () => {
  const usage = { cursor: { state: 'ok' }, claudeAgent: { state: 'ok' }, codex: { state: 'ok' }, 'codex-worker': { state: 'ok' } };
  for (const provider of ['codex', 'codex-worker']) {
    for (const use of ['codex-non-core-pr-review', 'codex-core-pr-first-review']) {
      const result = pickScheduleProvider(usage, [{ provider, model: 'gpt-6.3-astra' }, grok, opus], FIRE, { use });
      assert.deepEqual([result.pick, result.fallback], [grok, opus], use);
      assert.match(result.skipped[0].reason, /needs another vendor/);
    }
  }
});

test('only the configured Grok model serves its three review uses, with no end date', () => {
  const usage = { cursor: { state: 'ok' } };
  const other = { provider: 'cursor', model: 'composer-2.5' };
  for (const use of ['codex-non-core-pr-review', 'codex-core-pr-first-review', 'claude-non-core-pr-review-codex-out']) {
    for (const at of [FIRE, '2036-01-01T00:00:00.000Z']) {
      const result = pickScheduleProvider(usage, [other, { provider: 'cursor' }, grok], at, { use });
      assert.deepEqual(result.pick, grok, use);
      assert.equal(result.fallback, null, use);
      assert.deepEqual(result.skipped.map(s => s.state), ['ineligible', 'ineligible'], use);
    }
  }
  // Grok is a review sub-agent only (owner rulings, 3 and 30 Dec 2026).
  for (const use of ['gather-recon', 'mechanical-edits']) {
    const result = pickScheduleProvider(usage, [grok], FIRE, { use });
    assert.equal(result.ok, false, use);
    assert.equal(result.skipped[0].state, 'ineligible', use);
  }
});

test('a Cursor role that carries an end date is refused from that moment, even with fresh usage', () => {
  // Invented config: the real role has no end date, and the refusal must still work.
  const cutoff = '2027-03-01T19:00:00.000Z';
  const usage = { cursor: { state: 'ok' } };
  const config = structuredClone(loadConfig());
  config.roles['cursor.grok'] = { ...config.roles['cursor.grok'], model: 'invented-1', expires_at: cutoff };
  const invented = { provider: 'cursor', model: 'invented-1' };
  const use = 'codex-non-core-pr-review';
  assert.deepEqual(pickScheduleProvider(usage, [invented], '2027-03-01T18:59:59.999Z', { use, config }).pick, invented);
  for (const at of [cutoff, '2027-03-01T19:00:00.001Z']) {
    const result = pickScheduleProvider(usage, [invented], at, { use, config });
    assert.equal(result.ok, false, at);
    assert.equal(result.retry_after, null, at);
    assert.equal(result.skipped[0].state, 'ineligible', at);
    assert.match(result.skipped[0].reason, /expired/);
  }
});

test('a Cursor thread cannot be the scheduled caller because Grok is a child-only route', () => {
  const result = sp.checkScheduleCaller(withVendors({ cursor: vendor() }), grok, FIRE);
  assert.equal(result.decision, 'refuse');
  assert.match(result.reason, /T3 child/);
});

test('vendors: codex at 100 with a reset after fire time is skipped for both codex instances', () => {
  const usage = withVendors({ codex: fullCodex('2026-11-20T00:02:00.000Z'), antigravity: vendor({ source: 't3-cache:antigravity' }) });
  const r = pickFrom(usage, [codex, { provider: 'codex', model: 'gpt-6.1-sol' }, flash]);
  assert.equal(r.ok, true);
  assert.deepEqual(r.pick, flash);
  assert.equal(r.unverified, false);
  assert.deepEqual(r.skipped.map(s => [s.provider, s.state, s.resets_at]), [
    ['codex-worker', 'exhausted', '2026-11-20T00:02:00.000Z'],
    ['codex', 'exhausted', '2026-11-20T00:02:00.000Z'],
  ]);
});

test('vendors: codex at 100 that resets before fire time is allowed and verified', () => {
  const r = pickFrom(withVendors({ codex: fullCodex('2026-11-19T18:00:00.000Z') }), [codex, opus]);
  assert.deepEqual(r.pick, codex);
  assert.equal(r.unverified, false);
});

test('vendors: a full secondary window blocks too, until its own reset', () => {
  const usage = withVendors({ codex: vendor({ windows: [
    { id: 'primary', window: '7d', pct: 30, resets_at: '2026-11-22T00:00:00.000Z' },
    { id: 'secondary', window: '5h', pct: 100, resets_at: '2026-11-19T21:00:00.000Z' },
  ] }) });
  assert.equal(pickFrom(usage, [codex]).ok, false);
  assert.deepEqual(pickFrom(usage, [codex], '2026-11-19T22:00:00.000Z').pick, codex);
});

test('vendors: stale is unknown, never usable ahead of a known provider', () => {
  const usage = withVendors({ codex: vendor({ stale: true }) });
  const r = pickFrom(usage, [codex, opus]);
  assert.deepEqual(r.pick, opus);
  assert.equal(r.unverified, false);
  assert.deepEqual(r.fallback, codex);
  const only = pickFrom(usage, [codex]);
  assert.equal(only.ok, true);
  assert.equal(only.unverified, true);
  assert.match(only.reason, /^unknown: vendors\.codex is stale/);
});

test('vendors: no vendors key is unknown, with an explicit reason the caller must show', () => {
  const u = usageFromTokenlayer(tokenlayer([account()]), FIRE);
  assert.equal(u['codex-worker'].state, 'unknown');
  assert.equal(u.antigravity.state, 'unknown');
  const r = pickFrom(tokenlayer([account()]), [codex, flash]);
  assert.equal(r.unverified, true);
  assert.match(r.reason, /^unknown: usage\.json has no vendors block/);
  assert.deepEqual(pickFrom(tokenlayer([account()]), [codex, opus]).pick, opus);
});

test('vendors: a missing or null driver is unknown', () => {
  const r = pickFrom(withVendors({ codex: vendor(), kiro: null }), [flash, codex]);
  assert.deepEqual(r.pick, codex);
  assert.deepEqual(r.fallback, flash);
  assert.equal(usageFromTokenlayer(withVendors({ kiro: null }), FIRE).kiro.state, 'unknown');
});

test('vendors: all exhausted is an explicit refusal with the earliest reset', () => {
  const full = account({ weekly: { used_pct: 100, resets_at: '2026-11-22T00:00:00.000Z' } });
  const usage = { ...tokenlayer([full]), vendors: {
    codex: fullCodex('2026-11-20T00:02:00.000Z'),
    antigravity: vendor({ pct: 100, windows: [{ id: 'flash', window: '7d', pct: 100, resets_at: '2026-11-21T00:00:00.000Z' }] }),
  } };
  const r = pickFrom(usage, [codex, opus, flash]);
  assert.equal(r.ok, false);
  assert.equal(r.pick, undefined);
  assert.equal(r.retry_after, '2026-11-20T00:02:00.000Z');
  assert.equal(r.skipped.length, 3);
});

// AIDEV-NOTE: schedule_task has no provider field; a scheduled run uses the CALLER's provider
// (t3code OrchestratorMcpService.ts `parent?.thread.modelSelection ?? projectDefaultModelSelection`).
// The schedule-time check therefore looks at the caller only. Namespace import so these tests fail,
// not the whole file, where checkScheduleCaller does not exist.
import * as sp from '../schedule-provider.mjs';
import { loadConfig } from '../ci/check-model-role-drift.mjs';

const claudeCaller = { provider: 'claudeAgent', model: 'claude-opus-5-5' };
const fullClaude = account({ five_hour: { used_pct: 100, resets_at: '2026-11-19T22:00:00.000Z' } });

const rejected = { ...fullClaude, status: 'rejected' };
const scheduleRejected = over => sp.checkScheduleCaller(tokenlayer([{ ...rejected, ...over }]), claudeCaller, FIRE);

test('rejected accounts wait only for full windows', () => {
  const short = rejected.five_hour;
  const week = rejected.weekly;
  const result = scheduleRejected({});
  assert.equal(result.decision, 'schedule-after-reset');
  assert.equal(result.run_at, short.resets_at);
  assert.equal(scheduleRejected({ weekly: { ...week, resets_at: null } }).run_at, short.resets_at);
  assert.equal(scheduleRejected({ five_hour: week, weekly: { ...short, used_pct: 101 } }).run_at, short.resets_at);
  assert.equal(scheduleRejected({ weekly: { ...week, used_pct: 100 } }).run_at, week.resets_at);
  assert.equal(scheduleRejected({ weekly: { used_pct: 100, resets_at: null } }).decision, 'refuse');
  assert.equal(sp.checkScheduleCaller(tokenlayer([rejected]), claudeCaller, short.resets_at).decision, 'schedule-now');
});

test('unexplained rejections wait for both resets', () => {
  assert.equal(scheduleRejected({ five_hour: { ...rejected.five_hour, used_pct: 99 } }).run_at, rejected.weekly.resets_at);
});

test('incomplete rejection readings keep the later reset', () => {
  for (const used_pct of [undefined, null, '40', NaN, Infinity]) {
    assert.equal(scheduleRejected({ weekly: { ...rejected.weekly, used_pct } }).run_at, rejected.weekly.resets_at);
  }
  assert.equal(scheduleRejected({ weekly: null }).run_at, rejected.five_hour.resets_at);
});

test('projected weekly exhaustion can extend a rejection', () => {
  assert.equal(scheduleRejected({ projected_weekly_empty_at: rejected.five_hour.resets_at }).run_at, rejected.weekly.resets_at);
});

test('schedule time: Claude caller exhausted at fire time, codex fine -> schedule after Claude resets', () => {
  const usage = { ...tokenlayer([fullClaude]), vendors: { codex: vendor() } };
  // The fire-time pick happily says codex; that is not the provider the scheduled run uses.
  assert.equal(pickFrom(usage, [codex]).ok, true);
  const r = sp.checkScheduleCaller(usage, claudeCaller, FIRE);
  assert.equal(r.decision, 'schedule-after-reset');
  assert.equal(r.run_at, '2026-11-19T22:00:00.000Z');
});

test('schedule time: Claude caller fine -> schedule now, whatever codex reads', () => {
  for (const codexReading of [fullCodex('2026-11-20T00:02:00.000Z'), vendor({ stale: true }), undefined]) {
    const usage = { ...tokenlayer([account()]), vendors: codexReading ? { codex: codexReading } : {} };
    assert.equal(sp.checkScheduleCaller(usage, claudeCaller, FIRE).decision, 'schedule-now');
  }
});

test('schedule time: unknown caller usage, or exhausted with no reset, is refused', () => {
  const stale = sp.checkScheduleCaller({ ...tokenlayer([account()]), stale: true }, claudeCaller, FIRE);
  assert.equal(stale.decision, 'refuse');
  assert.match(stale.reason, /^unknown: /);
  const dead = sp.checkScheduleCaller(tokenlayer([account({ disabled: true })]), claudeCaller, FIRE);
  assert.equal(dead.decision, 'refuse');
  assert.equal(dead.run_at, undefined);
});

test('schedule time: a reset that runs into a later projected empty waits for the weekly reset', () => {
  const burning = account({
    five_hour: { used_pct: 100, resets_at: '2026-11-19T22:00:00.000Z' },
    projected_weekly_empty_at: '2026-11-19T21:00:00.000Z',
  });
  const r = sp.checkScheduleCaller(tokenlayer([burning]), claudeCaller, FIRE);
  assert.equal(r.decision, 'schedule-after-reset');
  assert.equal(r.run_at, '2026-11-22T00:00:00.000Z');
});

test('schedule time CLI: --caller prints the decision; refuse exits 3', () => {
  mkdirSync(join(root, 'docs.local/w263'), { recursive: true });
  const dir = mkdtempSync(join(root, 'docs.local/w263/cli-'));
  try {
    const cli = join(root, 'scripts/schedule-provider.mjs');
    const usagePath = join(dir, 'usage.json');
    writeFileSync(usagePath, JSON.stringify({ ...tokenlayer([fullClaude]), vendors: { codex: vendor() } }));
    const later = spawnSync('node', [cli, '--at', FIRE, '--usage', usagePath, '--caller', 'claudeAgent:claude-opus-5-5'], { encoding: 'utf8' });
    assert.equal(later.status, 0, later.stderr);
    assert.equal(JSON.parse(later.stdout).decision, 'schedule-after-reset');
    writeFileSync(usagePath, JSON.stringify({ ...tokenlayer([account()]), stale: true }));
    const refused = spawnSync('node', [cli, '--at', FIRE, '--usage', usagePath, '--caller', 'claudeAgent'], { encoding: 'utf8' });
    assert.equal(refused.status, 3, refused.stderr);
    assert.equal(JSON.parse(refused.stdout).decision, 'refuse');
  } finally {
    rmSync(dir, { recursive: true, force: true });
  }
});

const unknownClaude = account({
  status: 'unknown',
  five_hour: { used_pct: null, resets_at: null },
  weekly: { used_pct: null, resets_at: null },
});

test('unknown Claude accounts never prove room, alone or beside exhausted/disabled accounts', () => {
  for (const accounts of [[unknownClaude], [unknownClaude, fullClaude], [unknownClaude, account({ disabled: true })]]) {
    const usage = { ...tokenlayer(accounts), vendors: { codex: vendor() } };
    assert.equal(usageFromTokenlayer(usage, FIRE).claudeAgent.state, 'unknown');
    const caller = sp.checkScheduleCaller(usage, claudeCaller, FIRE);
    assert.equal(caller.decision, 'refuse');
    assert.match(caller.reason, /^unknown: /);
    assert.deepEqual(pickFrom(usage, [opus, codex]).pick, codex);
  }
});

test('a known healthy Claude account can serve beside unknown accounts', () => {
  assert.equal(usageFromTokenlayer(tokenlayer([unknownClaude, account()]), FIRE).claudeAgent.state, 'ok');
});

test('missing or nonfinite Claude window usage never proves room', () => {
  for (const changed of [
    { five_hour: null },
    { weekly: { used_pct: null, resets_at: null } },
    { five_hour: { used_pct: NaN, resets_at: null } },
  ]) {
    assert.equal(usageFromTokenlayer(tokenlayer([account(changed)]), FIRE).claudeAgent.state, 'unknown');
  }
});

const earlier = '2026-11-19T18:00:00.000Z';
const later = '2026-11-19T23:00:00.000Z';
const exhausted = resets_at => ({ state: 'exhausted', resets_at });

test('a manual reset cannot certify stale or missing caller usage', () => {
  for (const reset of [earlier, later]) {
    const extra = { [codex.provider]: exhausted(reset) };
    for (const usage of [null, withVendors({ codex: vendor({ stale: true }) })]) {
      const result = sp.checkScheduleCaller(usage, codex, FIRE, extra);
      assert.equal(result.decision, 'refuse');
      assert.match(result.reason, /^unknown:/);
    }
    const healthy = sp.checkScheduleCaller(withVendors({ codex: vendor() }), codex, FIRE, extra);
    assert.equal(healthy.decision, reset === earlier ? 'schedule-now' : 'schedule-after-reset');
  }
});

test('provider and model exhaustions retain every block in either order', () => {
  for (const [providerReset, modelReset] of [[earlier, later], [later, earlier], [earlier, null], [null, earlier]]) {
    const usage = { 'codex-worker': exhausted(providerReset), 'codex-worker/gpt-6.1-sol': exhausted(modelReset) };
    const r = pickScheduleProvider(usage, [codex], FIRE);
    assert.equal(r.ok, false);
    assert.equal(r.retry_after, providerReset === null || modelReset === null ? null : later);
    const caller = sp.checkScheduleCaller(withVendors({ codex: vendor() }), codex, FIRE, usage);
    assert.equal(sp.checkScheduleCaller(null, codex, FIRE, usage).decision, 'refuse');
    assert.equal(caller.decision, providerReset === null || modelReset === null ? 'refuse' : 'schedule-after-reset');
    if (caller.decision === 'schedule-after-reset') assert.equal(caller.run_at, later);
  }
});

test('elapsed exhaustion cannot verify an unknown provider or model', () => {
  for (const [providerEntry, modelEntry] of [
    [exhausted(earlier), { state: 'unknown' }],
    [{ state: 'unknown' }, exhausted(earlier)],
  ]) {
    const r = pickScheduleProvider({ 'codex-worker': providerEntry, 'codex-worker/gpt-6.1-sol': modelEntry }, [codex], FIRE);
    assert.equal(r.ok, true);
    assert.equal(r.unverified, true);
  }
});

test('merging exhaustions keeps the latest reset, with unknown end blocking, in either order', () => {
  for (const [a, b] of [[earlier, later], [later, earlier], [earlier, null], [null, later], [earlier, undefined]]) {
    const merged = mergeUsage({ 'codex-worker': exhausted(a) }, { 'codex-worker': exhausted(b) });
    assert.equal(merged['codex-worker'].resets_at, a == null || b == null ? null : later);
    assert.equal(pickScheduleProvider(merged, [codex], FIRE).ok, false);
  }
});

test('CLI refuses provider/model and repeated provider --out ties until the later reset', () => {
  const cli = join(root, 'scripts/schedule-provider.mjs');
  for (const second of ['codex/model', 'codex']) {
    const r = spawnSync('node', [cli, '--at', FIRE, '--out', `codex@${earlier}`, '--out', `${second}@${later}`, 'codex:model'], { encoding: 'utf8' });
    assert.equal(r.status, 3, r.stderr);
    assert.equal(JSON.parse(r.stdout).ok, false);
    assert.equal(JSON.parse(r.stdout).retry_after, later);
  }
});
