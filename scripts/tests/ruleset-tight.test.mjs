import { test, expect } from 'bun:test';
import { spawnSync } from 'node:child_process';
import { fileURLToPath } from 'node:url';
import { checkRuleset } from '../ci/ruleset-tight.mjs';

// Shape of GET /repos/{owner}/{repo}/rulesets/{id}; the "loose" form is master's ruleset before the merge-gate change.
const ruleset = ({ bypass = [], strict = true, checks = ['Loop-record', 'ratchet'] } = {}) => ({
  id: 1, name: 'fixture', target: 'branch', enforcement: 'active', bypass_actors: bypass,
  conditions: { ref_name: { include: ['refs/heads/master'], exclude: [] } },
  rules: [{ type: 'deletion' }, { type: 'required_status_checks', parameters: {
    strict_required_status_checks_policy: strict, required_status_checks: checks.map(context => ({ context })) } }],
});
const admin = [{ actor_id: 5, actor_type: 'RepositoryRole', bypass_mode: 'always' }];

test('tight ruleset passes', () => {
  expect(checkRuleset(ruleset())).toEqual({ ok: true, problems: [], notes: [] });
});

test('the pre-change ruleset (admin bypass, non-strict) fails on both holes', () => {
  const result = checkRuleset(ruleset({ bypass: admin, strict: false }));
  expect(result.ok).toBe(false);
  expect(result.problems.some(p => p.startsWith('bypass_actors is not empty'))).toBe(true);
  expect(result.problems).toContain('strict_required_status_checks_policy is not true');
});

test('a hidden bypass_actors field is unproven, never empty', () => {
  const { bypass_actors, ...hidden } = ruleset();
  expect(bypass_actors).toEqual([]);
  const result = checkRuleset(hidden);
  expect(result.ok).toBe(false);
  expect(result.problems[0]).toContain('cannot see bypass_actors');
  // --visible (CI row, GITHUB_TOKEN): passes on what it can see and says the bypass check was not made.
  const visible = checkRuleset(hidden, { visibleOnly: true });
  expect(visible.ok).toBe(true);
  expect(visible.notes[0]).toContain('NOT checked here');
  // --visible still checks bypass_actors when the token can see it, and still fails a non-strict ruleset.
  expect(checkRuleset(ruleset({ bypass: admin }), { visibleOnly: true }).ok).toBe(false);
  const { bypass_actors: _, ...hiddenLoose } = ruleset({ strict: false });
  expect(checkRuleset(hiddenLoose, { visibleOnly: true }).problems).toContain('strict_required_status_checks_policy is not true');
});

test('missing strict, missing ratchet check, disabled enforcement and junk all fail', () => {
  expect(checkRuleset(ruleset({ checks: ['Loop-record'] })).problems).toContain('ratchet is not a required check');
  expect(checkRuleset({ ...ruleset(), rules: [] }).problems).toContain('no required_status_checks rule');
  expect(checkRuleset({ ...ruleset(), enforcement: 'evaluate' }).ok).toBe(false);
  expect(checkRuleset(ruleset({ bypass: null })).ok).toBe(false);
  expect(checkRuleset(null).ok).toBe(false);
});

test('the ruleset must target master: include covers it, exclude does not', () => {
  const refs = (include, exclude = []) => ({ ...ruleset(), conditions: { ref_name: { include, exclude } } });
  for (const include of [['refs/heads/master'], ['~DEFAULT_BRANCH'], ['~ALL'], ['refs/heads/*']]) expect(checkRuleset(refs(include)).ok).toBe(true);
  for (const [include, exclude] of [[['refs/heads/main']], [[]], [['~ALL'], ['refs/heads/master']], [['~ALL'], ['~DEFAULT_BRANCH']], [['refs/heads/*'], ['refs/heads/mas*']]]) {
    expect(checkRuleset(refs(include, exclude)).problems[0]).toStartWith('does not target master');
  }
  expect(checkRuleset({ ...ruleset(), conditions: undefined }).ok).toBe(false);
  expect(checkRuleset({ ...ruleset(), target: 'tag' }).ok).toBe(false);
  expect(checkRuleset(refs(['~ALL'], ['refs/heads/release/*'])).ok).toBe(true);
});

// Real GET responses for ruleset 23948189 before and after Etan's 2026-11-29 change, through the CLI.
const cli = (...args) => spawnSync('node', [fileURLToPath(new URL('../ci/ruleset-tight.mjs', import.meta.url)), ...args], { encoding: 'utf8' });
const saved = name => fileURLToPath(new URL(`./fixtures/ruleset/23948189-${name}.json`, import.meta.url));

test('the saved pre-change ruleset FAILs in full mode and the applied one PASSes', () => {
  const before = cli('--file', saved('before'));
  expect(before.status).toBe(1);
  expect(before.stderr).toContain('bypass_actors is not empty');
  expect(before.stderr).toContain('strict_required_status_checks_policy is not true');
  expect(cli('--visible', '--file', saved('before')).status).toBe(1);
  const after = cli('--file', saved('after'));
  expect(after.status).toBe(0);
  expect(after.stdout).toContain('has no bypass actors');
  expect(cli('--file').status).toBe(2);
  expect(cli('--file', saved('missing')).status).toBe(1);
});
