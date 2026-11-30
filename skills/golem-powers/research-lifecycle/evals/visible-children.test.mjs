import assert from 'node:assert/strict';
import { readFileSync, existsSync } from 'node:fs';
import test from 'node:test';
const read = name => readFileSync(new URL('../' + name, import.meta.url), 'utf8');
test('research verification uses visible model-pinned subscription children', () => {
  const skill = read('SKILL.md').split('## VERIFY BEFORE STORE')[1].split('## THE LIFECYCLE')[0];
  const coordinator = read('references/coordinator.md');
  for (const text of [skill, coordinator]) {
    assert.match(text, /delegate_task/);
    assert.match(text, /claude\.research\.verifier/);
    assert.match(text, /fastMode:\s*false/);
    assert.match(text, /standards\/model-roles\.json/);
    assert.doesNotMatch(text, /verify-section\.mjs|API-key launcher|never a subscription/);
  }
  assert.match(skill, /VERIFIER_ROLE=claude\.research\.verifier/);
  assert.match(coordinator, /providerInstanceId: "claudeAgent"/);
  assert.match(coordinator, /at most 2 concurrent verifier children/);
  assert.match(coordinator, /queue the rest/);
  assert.match(coordinator, /start the next queued section only when a running child finishes/);
  assert.match(coordinator, /pass `fastMode: false` wherever the model offers that option/);
  assert.match(coordinator, /pass no fastMode option for a model that does not offer it/);
  assert.match(coordinator, /isolation: "shared"/);
  assert.match(coordinator, /blind grades returned at/);
  assert.match(coordinator, /verifier verdicts supplied at/);
  assert.match(coordinator, /only its section/);
  assert.match(coordinator, /exit code or signal/);
  assert.match(coordinator, /stderr/);
  assert.match(read('references/adjudicator.md'), /never adjudicates its own section/);
});
test('production API launcher is retired', () => {
  assert.equal(existsSync(new URL('../scripts/verify-section.mjs', import.meta.url)), false);
});
