import assert from 'node:assert/strict';
import { test, afterEach } from 'node:test';
import { readFileSync, mkdtempSync, mkdirSync, writeFileSync, rmSync } from 'node:fs';
import { join } from 'node:path';
import { spawnSync } from 'node:child_process';
import { validate, lint, loadConfig } from '../ci/check-model-role-drift.mjs';
import { resolveModelRole } from '../model-roles.mjs';
const root = new URL('../../', import.meta.url).pathname;
const config = () => JSON.parse(readFileSync(join(root, 'standards/model-roles.json')));
const schema = () => JSON.parse(readFileSync(join(root, 'standards/model-roles.schema.json')));
const dirs = [];
afterEach(() => dirs.splice(0).forEach(d => rmSync(d, { recursive: true, force: true })));
function fixture(text, file = 'skills/example/SKILL.md') {
  mkdirSync(join(root, 'docs.local/cx27'), { recursive: true });
  const dir = mkdtempSync(join(root, 'docs.local/cx27/fixture-'));
  dirs.push(dir);
  mkdirSync(join(dir, 'standards'), { recursive: true });
  mkdirSync(join(dir, 'skills/example/agents'), { recursive: true });
  writeFileSync(join(dir, file), text);
  return dir;
}
test('allowlist pairs must be unique even with different reasons', () => {
  const { exclusions } = JSON.parse(readFileSync(join(root, 'scripts/ci/model-role-allowlist.json')));
  assert.equal(new Set(exclusions.map(e => JSON.stringify([e.file, e.marker]))).size, exclusions.length);
  const dir = fixture('sample');
  const entry = { file: 'example.md', marker: 'sample', reason: 'history' };
  assert.throws(() => lint(dir, config(), [entry, { ...entry, reason: 'other' }]), /duplicate allowlist/);
  assert.doesNotThrow(() => lint(dir, config(), [entry, { ...entry, file: 'other.md' }]));
});

test('schema accepts canonical config and rejects invalid contracts', () => {
  assert.deepEqual(validate(config(), schema()), []);
  for (const mutate of [c => delete c.schema, c => delete c.roles,
    c => delete c.roles['claude.judgment'].model,
    c => c.roles['claude.judgment'].status = 'unmeasured',
    c => c.roles['claude.judgment'].use_for = 7]) {
    const bad = config(); mutate(bad); assert.ok(validate(bad, schema()).length);
  }
});
test('schema forbids effort and effort notes on every role', () => {
  for (const name of [...Object.keys(config().roles), 'claude.future', 'custom.future']) {
    for (const key of ['effort', 'effort_note']) {
      const bad = config();
      bad.roles[name] ??= { model: 'future', use_for: 'lookup' };
      bad.roles[name][key] = 'high';
      const errors = validate(bad, schema());
      assert.ok(errors.length, `${name}.${key}`);
      if (key === 'effort') assert.match(errors.join('\n'), /effort does not belong in model-roles: declare it per \/large-plan phase/);
      const dir = fixture('# Role validation');
      writeFileSync(join(dir, 'standards/model-roles.json'), JSON.stringify(bad));
      writeFileSync(join(dir, 'standards/model-roles.schema.json'), JSON.stringify(schema()));
      assert.throws(() => loadConfig(dir), /unexpected property/);
    }
  }
});
test('schema requires Gemini launcher tiers and retains generic allOf and not validation', () => {
  for (const name of ['gemini.gather.text', 'gemini.gather.visual', 'gemini.future']) {
    const bad = config(); bad.roles[name] ??= { model: 'future', use_for: 'lookup' };
    delete bad.roles[name].launcher_tier;
    assert.ok(validate(bad, schema()).some(e => e.includes('launcher_tier')), name);
  }
  assert.deepEqual(validate({ ok: true }, { allOf: [{ required: ['ok'] }], not: { required: ['forbidden'] } }), []);
  assert.ok(validate({}, { allOf: [{ required: ['ok'] }] }).length);
  assert.ok(validate({ forbidden: true }, { not: { required: ['forbidden'] } }).length);
});
// AIDEV-NOTE: owner rulings 2026-12-01, 2026-12-16, 21 Dec 2026 and 23 Dec 2026: Antigravity (Neon or any Gemini)
// has exactly six uses. gemini.judgment (Neon) carries all six in use_only; the gemini.gather.* roles (Flash,
// Hydrogen) carry the first three, because the public websites design review, the hold-only third voice and the
// throwaway speed-up proof are Neon's alone. Every role names the forbidden routes in never_for (Neon's says code
// review); the schema refuses a gemini role without them.
const ANTIGRAVITY_USES = ['orchestrator-shadow-seats', 'narration-scripts', 'tokenlayer-dashboard-ui-design'];
const NEON_USES = [...ANTIGRAVITY_USES, 'public-websites-design-review', 'pr-hold-third-voice', 'throwaway-speedup-proof'];
const usesFor = name => (name === 'gemini.judgment' ? NEON_USES : ANTIGRAVITY_USES);
test('every Gemini role is restricted to its Antigravity uses and never_for names review, build, council, lead, gather and recon', () => {
  const gemini = Object.entries(config().roles).filter(([name]) => name.startsWith('gemini.'));
  assert.deepEqual(gemini.map(([name]) => name).sort(), ['gemini.gather.text', 'gemini.gather.visual', 'gemini.judgment']);
  for (const [name, role] of gemini) {
    assert.deepEqual(role.use_only, usesFor(name), `${name}: use_only`);
    for (const word of ['review', 'build', 'council', 'lead', 'gather', 'recon']) assert.match(role.never_for, new RegExp(`\\b${word}\\b`), `${name}: never_for names ${word}`);
    // The only review any Gemini role may name is Neon's design review for the public websites sprint.
    const grant = role.use_for.replace('design review for the public websites sprint', '');
    assert.doesNotMatch(grant, /\b(review|R4|lead seat|holistic builds|audits|OCR)\b/, `${name}: use_for grants a forbidden route`);
  }
  assert.match(config().roles['gemini.judgment'].never_for, /^code review or the required other-vendor review/);
  for (const field of ['use_only', 'never_for']) {
    const bad = config(); delete bad.roles['gemini.judgment'][field];
    assert.ok(validate(bad, schema()).some(e => e.includes(field)), `schema requires ${field}`);
  }
  const bad = config(); bad.roles['gemini.judgment'].use_only = ['review'];
  assert.ok(validate(bad, schema()).some(e => e.includes('use_only')), 'schema refuses a use outside the five');
  // The design review and the hold are Neon's: a Flash or Hydrogen role that lists either is refused.
  for (const name of ['gemini.gather.text', 'gemini.gather.visual']) {
    const c = config(); c.roles[name].use_only = NEON_USES;
    assert.ok(validate(c, schema()).some(e => e.includes('use_only')), `${name}: design review must be refused`);
    const h = config(); h.roles[name].use_only = [...ANTIGRAVITY_USES.slice(1), 'pr-hold-third-voice'];
    assert.ok(validate(h, schema()).some(e => e.includes('use_only')), `${name}: the hold must be refused`);
    const p = config(); p.roles[name].use_only = [...ANTIGRAVITY_USES.slice(1), 'throwaway-speedup-proof'];
    assert.ok(validate(p, schema()).some(e => e.includes('use_only')), `${name}: the throwaway proof must be refused`);
    const d = config(); d.roles[name].never_for = config().roles['gemini.judgment'].never_for;
    assert.ok(validate(d, schema()).some(e => e.includes('never_for')), `${name}: Neon's never_for must be refused`);
  }
  const old = config(); old.roles['gemini.judgment'].use_only = ANTIGRAVITY_USES;
  assert.ok(validate(old, schema()).some(e => e.includes('use_only')), 'Neon without the design review is refused');
  // Owner ruling 21 Dec 2026: Neon without the hold-only third voice (master's four uses) is refused too.
  const four = config(); four.roles['gemini.judgment'].use_only = NEON_USES.slice(0, 4);
  assert.ok(validate(four, schema()).some(e => e.includes('use_only')), 'Neon without the hold is refused');
  // Owner ruling, 23 Dec 2026: Neon without the throwaway speed-up proof (master's five uses) is refused too.
  const five = config(); five.roles['gemini.judgment'].use_only = NEON_USES.slice(0, 5);
  assert.ok(validate(five, schema()).some(e => e.includes('use_only')), 'Neon without the throwaway proof is refused');
  const proof = config().roles['gemini.judgment'];
  assert.match(proof.never_for, /build \(the throwaway speed-up proof is the one exception: never pushed, never a PR, never merged or copied over\)/);
  assert.match(proof.use_for, /branch never pushed or opened as a PR; claude\.build or the Codex builder then builds the real thing/);
  for (const rule of ['dispatched only by the lead who owns the measured problem, one at a time per lead, after a baseline measurement exists', 'no installs of any kind', 'never another Gemini', 'antigravity-brief-gate lets only this use name a build command', 'still refuses an install command', 'reruns the measurement once',
    // Codex r1 on #1720: Neon is the only Gemini candidate for a proof, the normal builders stay eligible; invented
    // data only and no secret from any source.
    'For throwaway-speedup-proof, the Neon models listed here are the only Gemini candidates; the normal builders (Codex, Claude and the Antigravity Claude pool) stay eligible picks and fallbacks for it.',
    'invented data only with no copy or export of real records', 'no secret from any source (file, environment, key store or CLI)']) assert.ok(proof.t3_delegate.check.includes(rule), rule);
  assert.doesNotMatch(proof.t3_delegate.check, /fallback for public-websites-design-review, pr-hold-third-voice or throwaway-speedup-proof/);
  const hold = config().roles['gemini.judgment'];
  assert.match(hold.never_for, /hold-only third voice are read-only and extra, never counted as one/);
  for (const rule of ['its concern holds the merge until the lead answers it', 'it never counts as a review', 'em dashes stripped']) assert.ok(hold.t3_delegate.check.includes(rule), rule);
  // Codex r1 on #1454 (P3): the schema enforces the exact set, not only the vocabulary.
  for (const [label, mutate] of [
    ['duplicate narration-only entries', r => { r.use_only = ['narration-scripts', 'narration-scripts', 'narration-scripts']; }],
    ['a subset of the uses', r => { r.use_only = ['narration-scripts']; }],
    ['a Grok use', r => { r.use_only = ['mechanical-edits', ...r.use_only.slice(1)]; }],
    ['an extra entry', r => { r.use_only = [...r.use_only, 'narration-scripts']; }],
    ['never_for "nothing"', r => { r.never_for = 'nothing'; }],
  ]) {
    for (const name of ['gemini.gather.text', 'gemini.gather.visual', 'gemini.judgment']) {
      const c = config(); mutate(c.roles[name]);
      assert.ok(validate(c, schema()).length, `${name}: ${label} must be refused`);
    }
  }
  // Non-Gemini roles keep a free-text never_for.
  const free = config(); free.roles['claude.judgment'].never_for = 'nothing';
  assert.deepEqual(validate(free, schema()), []);
});
const GROK_USES = ['codex-non-core-pr-review', 'codex-core-pr-first-review', 'claude-non-core-pr-review-codex-out'];
test('Grok Build resolves through the Cursor provider with high reasoning and fast mode off', () => {
  const configured = config();
  const role = configured.roles['cursor.grok'];
  assert.ok(role, 'cursor.grok must be configured');
  assert.equal(role.model, 'grok-4.7');
  // Owner ruling, 30 Dec 2026: first reviewer of all Codex-built work, renewed with no end date.
  // Same day, second ruling: while Codex is out, also Claude-built work off core paths.
  assert.deepEqual(role.use_only, GROK_USES);
  assert.match(role.never_for, /review of Claude-built work on a core path, any review of Claude-built work while Codex answers/);
  assert.match(role.gate, /the lead first checks that Codex is out/);
  assert.equal(role.expires_at, undefined);
  assert.equal(role.t3_delegate.provider, 'cursor');
  assert.deepEqual(role.t3_delegate.options, { fastMode: false, reasoning_effort: 'high' });
  for (const [field, mutate] of [
    ['model', r => { r.model = 'default'; }],
    ['expires_at', r => { r.expires_at = ''; }],
    ['provider', r => { r.t3_delegate.provider = 'codex'; }],
    ['fastMode', r => { r.t3_delegate.options.fastMode = true; }],
    ['fastMode', r => { delete r.t3_delegate.options.fastMode; }],
    ['reasoning_effort', r => { r.t3_delegate.options.reasoning_effort = 'low'; }],
    ['use_only', r => { r.use_only = ['core-pr-review']; }],
    ['use_only', r => { r.use_only = [GROK_USES[0], GROK_USES[1], GROK_USES[1]]; }],
    ['use_only', r => { r.use_only = GROK_USES.slice(0, 2); }],
    ['use_only', r => { r.use_only = [...GROK_USES.slice(0, 2), 'claude-core-pr-review']; }],
    ['use_only', r => { r.use_only = ['gather-recon']; }],
    ['use_only', r => { r.use_only = ['non-core-pr-review']; }],
    ['use_only', r => { r.use_only = [GROK_USES[0]]; }],
    ['never_for', r => { delete r.never_for; }],
    ['use_only', r => { r.use_only = [...GROK_USES.slice(0, 2), 'mechanical-edits']; }],
  ]) {
    const bad = structuredClone(configured);
    mutate(bad.roles['cursor.grok']);
    assert.ok(validate(bad, schema()).some(error => error.includes(field)), field);
  }
});

test('Grok Build has no end date: it resolves long after the old cutoff', t => {
  t.mock.method(Date, 'now', () => Date.parse('2036-01-01T00:00:00.000Z'));
  assert.equal(resolveModelRole('cursor.grok', root), 'grok-4.7');
  const cli = spawnSync(process.execPath, [join(root, 'scripts/model-roles.mjs'), 'cursor.grok', '--field', 'model'], { encoding: 'utf8' });
  assert.equal(cli.status, 0, cli.stderr);
  assert.equal(cli.stdout, 'grok-4.7\n');
});

test('a role that carries an end date resolves until that moment and is refused from it on', t => {
  // An invented role: no configured role carries expires_at today, and the refusal must still work.
  const cutoff = '2027-03-01T19:00:00.000Z';
  const dir = fixture('sample');
  const withRole = config();
  withRole.roles['invented.temporary'] = { model: 'invented-1', use_for: 'proving the end date', expires_at: cutoff };
  writeFileSync(join(dir, 'standards/model-roles.json'), JSON.stringify(withRole));
  writeFileSync(join(dir, 'standards/model-roles.schema.json'), JSON.stringify(schema()));
  const clockMock = t.mock.method(Date, 'now', () => Date.parse(cutoff) - 1);
  assert.equal(resolveModelRole('invented.temporary', dir), 'invented-1');
  clockMock.mock.mockImplementation(() => Date.parse(cutoff));
  assert.throws(() => resolveModelRole('invented.temporary', dir), /expired/);
  assert.equal(resolveModelRole('cursor.grok', dir), 'grok-4.7');
  const runAt = at => {
    const clock = `data:text/javascript,${encodeURIComponent(`Date.now = () => ${Date.parse(at)};`)}`;
    return spawnSync(process.execPath, ['--import', clock, join(root, 'scripts/model-roles.mjs'), 'invented.temporary'],
      { encoding: 'utf8', env: { ...process.env, GOLEMS_MODEL_ROLES_ROOT: dir } });
  };
  const before = runAt('2027-03-01T18:59:59.999Z');
  assert.equal(before.status, 0, before.stderr);
  assert.equal(before.stdout.trim(), 'invented-1');
  const atCutoff = runAt(cutoff);
  assert.equal(atCutoff.status, 2, atCutoff.stdout);
  assert.match(atCutoff.stderr, /expired/);
});
test('resolver known, unknown, candidate and optional fields', () => {
  const run = (...args) => spawnSync(process.execPath, [join(root, 'scripts/model-roles.mjs'), ...args], { encoding: 'utf8' });
  const known = run('claude.judgment'); assert.equal(known.status, 0); assert.equal(known.stdout, 'claude-opus-5-5\n');
  assert.equal(run('unknown').status, 2);
  const candidate = run('codex.subagent.mechanical'); assert.equal(candidate.status, 2); assert.equal(candidate.stdout, ''); assert.match(candidate.stderr, /unbenched model role/);
  assert.equal(run('claude.weave.reader', '--field', 'model').stdout, 'claude-opus-5-6\n');
  assert.equal(run('claude.subagent.cheap', '--field', 'alias').stdout, 'sonnet\n');
  const rejected = run('codex.implement', '--field', 'effort');
  assert.equal(rejected.status, 2);
  assert.equal(rejected.stdout, '');
  assert.match(rejected.stderr, /usage:.*model\|alias\|launcher_tier/);
  assert.equal(run('gemini.gather.visual', '--field', 'launcher_tier').stdout, 'flash-high\n');
  assert.equal(run('claude.judgment', '--field', 'missing').status, 2);
});
test('the Claude builder and the Claude reviewer are separate roles with their own options', () => {
  // Owner ruling, 27 Dec 2026: Opus 5.6 at medium builds; Opus 5.5 reviews Codex-built work until a paired review test.
  const run = (...args) => spawnSync(process.execPath, [join(root, 'scripts/model-roles.mjs'), ...args], { encoding: 'utf8' });
  const build = run('claude.build', '--field', 'model');
  assert.equal(build.status, 0, build.stderr);
  assert.equal(build.stdout, 'claude-opus-5-6\n');
  const { 'claude.build': builder, 'claude.judgment': judge } = config().roles;
  // T3 refuses the builder when fastMode is passed, so its options are exactly the effort.
  assert.deepEqual(builder.t3_delegate.options, { effort: 'medium' });
  assert.deepEqual(judge.t3_delegate.options, { fastMode: false });
  assert.match(builder.never_for, /review of Codex-built work, deletion or test-edit decisions/);
  // The short name opus can mean another Opus, so the builder has no alias to resolve.
  const alias = run('claude.build', '--field', 'alias');
  assert.equal(alias.status, 2);
  assert.equal(alias.stdout, '');
});
test('Claude mechanical checks and waits resolve their own role, apart from the cheap tier', () => {
  // Etan 2026-10-19 21:07, via orc: mechanical checks and waits go to the mechanical tier.
  const run = (...args) => spawnSync(process.execPath, [join(root, 'scripts/model-roles.mjs'), ...args], { encoding: 'utf8' });
  const role = config().roles['claude.subagent.mechanical'];
  assert.equal(role.model, 'claude-haiku-5-5');
  assert.equal(role.alias, 'haiku');
  assert.notEqual(role.status, 'candidate');
  assert.match(role.use_for, /mechanical checks and waits/);
  assert.match(role.never_for, /judgment/);
  const model = run('claude.subagent.mechanical'); assert.equal(model.status, 0, model.stderr); assert.equal(model.stdout, 'claude-haiku-5-5\n');
  assert.equal(run('claude.subagent.mechanical', '--field', 'alias').stdout, 'haiku\n');
  assert.equal(run('claude.subagent.cheap', '--field', 'alias').stdout, 'sonnet\n');
});
test('mechanical candidate resolves only for an authorised --use purpose', () => {
  const run = (...args) => spawnSync(process.execPath, [join(root, 'scripts/model-roles.mjs'), ...args], { encoding: 'utf8' });
  const model = config().roles['codex.subagent.mechanical'].model;
  assert.equal(model, 'gpt-6-luna');
  for (const use of ['watcher', 'codex-internal-subagent']) {
    const ok = run('codex.subagent.mechanical', '--use', use); assert.equal(ok.status, 0, ok.stderr); assert.equal(ok.stdout, `${model}\n`);
  }
  for (const args of [['--use', 'watcher', '--field', 'model'], ['--field', 'model', '--use', 'watcher']]) {
    const ok = run('codex.subagent.mechanical', ...args); assert.equal(ok.status, 0, ok.stderr); assert.equal(ok.stdout, `${model}\n`);
  }
  const other = run('codex.subagent.mechanical', '--use', 'other'); assert.equal(other.status, 2); assert.equal(other.stdout, ''); assert.match(other.stderr, /unbenched model role/);
  for (const args of [['--use'], ['--use', 'watcher', '--use', 'watcher'], ['--use', 'watcher', '--bogus'], ['--field']]) {
    const bad = run('codex.subagent.mechanical', ...args); assert.equal(bad.status, 2, args.join(' ')); assert.equal(bad.stdout, ''); assert.match(bad.stderr, /usage:/);
  }
  assert.equal(run('claude.judgment', '--use', 'watcher').status, 0);
  assert.match(config().roles['codex.subagent.mechanical'].gate, /Etan 2026-10-18 23:25.*watcher/s);
  assert.equal(config().roles['codex.subagent.mechanical'].status, 'candidate');
});
test('security implementation resolves its configured model and preserves the key gate', () => {
  const role = loadConfig().roles['codex.security'];
  assert.ok(role, 'codex.security must be a configured role');
  assert.equal(role.use_for, 'security implementation (interim Blue-less route)');
  assert.equal(role.gate, 'Daybreak Blue resumes this role when Etan has hardware keys: one-line model swap');
  const result = spawnSync(process.execPath, [join(root, 'scripts/model-roles.mjs'), 'codex.security', '--field', 'model'], { encoding: 'utf8' });
  assert.equal(result.status, 0, result.stderr);
  assert.equal(result.stdout, `${role.model}\n`);
});
test('prescriptions fail including CLI tiers and agent frontmatter', () => {
  for (const text of ['Use `gpt-6.3-astra` for implementation.', '`-m flash-high`', 'UX judgment stays on Opus.', 'Opus implements; Codex reviews.', 'Agent routing: Claude → Sonnet', '---\nmodel: sonnet\n---']) {
    const result = lint(fixture(text), config(), []); assert.equal(result.hits.length, 1, text);
  }
});
test('evidence sections and same-line dated history pass with notices', () => {
  const result = lint(fixture('# Evidence\nUse gpt-6.3-astra\n## Subsection\nUse gpt-6-luna\n# Instructions\n2026-09-30: use sonnet'), config(), []);
  assert.equal(result.hits.length, 0); assert.equal(result.exemptions.length, 3);
  assert.equal(lint(fixture('# Evidence\nUse gpt-6-luna\n# Instructions\nUse gpt-6-luna'), config(), []).hits.length, 1);
});
test('content-marker exclusions are explicit and validate reasons', () => {
  const dir = fixture('Use gpt-6.3-astra');
  const allow = [{ file: 'skills/example/SKILL.md', marker: 'Use gpt-6.3-astra', reason: 'PR2-wiring' }];
  const result = lint(dir, config(), allow); assert.equal(result.hits.length, 0); assert.equal(result.exemptions.length, 1);
  assert.throws(() => lint(dir, config(), [{ ...allow[0], reason: '' }]), /reason/);
});
test('declared agent role enforces alias and cannot be allowlisted away', () => {
  const file = 'skills/example/agents/worker.md';
  const text = '---\nrole: claude.subagent.cheap\nmodel: opus\n---';
  assert.equal(lint(fixture(text, file), config(), [{ file, marker: 'model: opus', reason: 'PR2-wiring' }]).hits.length, 1);
  assert.equal(lint(fixture(text.replace('opus', 'sonnet'), file), config(), []).hits.length, 0);
  assert.equal(lint(fixture(text.replace('claude.subagent.cheap', 'unknown'), file), config(), []).hits.length, 1);
});
test('agents without a role emit migration notice', () => {
  const result = lint(fixture('---\nmodel: sonnet\n---', 'skills/example/agents/worker.md'), config(), []);
  assert.equal(result.hits.length, 0); assert.match(result.notices.join('\n'), /without role/);
});
