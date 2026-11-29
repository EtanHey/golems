import { test } from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { execFileSync, spawnSync } from 'node:child_process';
import { fileURLToPath } from 'node:url';

// Same assertions against a Git ref or the working tree; never sends a request.
const repoRoot = new URL('../../', import.meta.url);
const gitOptions = { cwd: fileURLToPath(repoRoot), encoding: 'utf8' };
const prefix = 'skills/golem-powers/grokbot/';
const read = (file) => process.env.GROKBOT_CONTRACT_REF
  ? execFileSync('git', ['show', `${process.env.GROKBOT_CONTRACT_REF}:${prefix}${file}`], { ...gitOptions, stdio: ['ignore', 'pipe', 'pipe'] })
  : readFileSync(new URL(`${prefix}${file}`, repoRoot), 'utf8');

test('relay route keeps the ask in the orc thread and sends only one pointer', () => {
  for (const file of ['SKILL.md', 'workflows/ask.md']) {
    const text = read(file).replace(/\s+/g, " ");
    assert.match(text, /Only orc sends/);
    assert.match(text, /full ask.*orc thread/i);
    assert.match(text, /relay request/);
    assert.match(text, /one pointer with no ask text/i);
    assert.match(text, /reads the thread and relays/);
    assert.match(text, /no repeat sends/i);
  }
});

test('HTTP 200 cannot prove acted and the pointer starts UNPROVEN', () => {
  for (const file of ['SKILL.md', 'workflows/ask.md']) {
    const text = read(file).replace(/\s+/g, " ");
    assert.match(text, /200.*only.*pointer.*receipt/i);
    assert.match(text, /ACTED only when.*answers in the thread/);
    assert.match(text, /UNPROVEN until.*first answered relay/);
  }
});

test('read-only asks cannot create schedules or change the routine', () => {
  for (const file of ['SKILL.md', 'workflows/ask.md']) {
    const text = read(file).replace(/\s+/g, " ");
    assert.match(text, /read-only scouting and research/);
    assert.match(text, /one ask per item/i);
    assert.match(text, /Never ask for a new routine or a scheduled run/);
    assert.match(text, /Never change, re-point or test the webhook routine/);
    assert.match(text, /log-only/);
    assert.match(text, /No usage-budget gate/);
  }
});

test('registry requires explicit configuration with no default and stops on missing input', () => {
  const text = read('SKILL.md').replace(/\s+/g, " ");
  assert.match(text, /requires: - GROKBOT_REGISTRY_PATH/);
  assert.match(text, /GROKBOT_REGISTRY_PATH` is required, with no default/);
  assert.match(text, /unset or empty, stop and ask orc/);
  assert.doesNotMatch(text, /GROKBOT_REGISTRY_PATH[:-][-=+?]?/);
  assert.match(text, /Orc keeps the private registry on its own machine and sets the variable there/);
  assert.match(text, /Read only this one resolved path/);
  assert.match(text, /missing.*stop.*ask orc/i);
  assert.match(text, /never read.*transcript.*payload/i);
});

test('public skill files contain no deployment identities, URLs or secret-file paths', () => {
  for (const file of ['SKILL.md', 'workflows/ask.md', 'workflows/create.md', 'evals/evals.json']) {
    const text = read(file).replace(/\s+/g, " ");
    assert.doesNotMatch(text, /\/Users\/|https?:\/\/|\.config\/|[^\s]*\.(?:env|pem|key)\b|(?:secret|token|webhook)[-_](?:file|path)\s*[:=]\s*[~/]/i);
  }
});

test('public grokbot files obey all repository publication pattern classes', () => {
  // Consume the source policy rather than maintaining a second pattern list.
  const policy = JSON.parse(execFileSync('ruby', ['-ryaml', '-rjson', '-e',
    'd = YAML.load_file(ARGV[0]); puts JSON.generate(d.fetch("forbidden_classes").merge(d.fetch("push_patterns")).select { |_, r| r.key?("patterns") })',
    fileURLToPath(new URL('scripts/publish-boundary-policy.yaml', repoRoot))], { encoding: 'utf8' }));
  assert.ok(policy['private-structure'].patterns.length > 0);
  const files = execFileSync('git', ['ls-files', '--', prefix], gitOptions).trim().split('\n');
  files.push('scripts/tests/grokbot-contract.test.mjs');
  for (const file of files) {
    const text = file.startsWith(prefix) ? read(file.slice(prefix.length)) : readFileSync(new URL(file, repoRoot), 'utf8');
    for (const [name, rule] of Object.entries(policy)) {
      assert.ok(Array.isArray(rule.patterns) && rule.patterns.length > 0, name);
      // These files require no policy exemptions; reject every pattern match.
      for (const pattern of rule.patterns) {
        assert.equal(typeof pattern, 'string', name);
        const result = spawnSync('grep', ['-E', '-i', '-q', '--', pattern], { input: text, encoding: 'utf8', env: { ...process.env, LC_ALL: 'C' } });
        assert.equal(result.status, 1, `${file}: ${name} must have no matches (grep status ${result.status})`);
      }
    }
  }
});

test('create frame and named eval cases cover registry and relay failures', () => {
  const frame = read('workflows/create.md');
  for (const field of ['name', 'role', 'specialties', 'reached_via', 'asks_we_send', 'output', 'status', 'last_verified', 'notes']) {
    assert.match(frame, new RegExp('`' + field + '`'));
  }
  const evals = JSON.parse(read('evals/evals.json'));
  for (const name of ['named-command', 'named-collector', 'named-relay', 'unnamed-scout', 'github-control', 'no-repeat-send', 'receipt-is-not-acted', 'no-routine-request', 'public-boundary', 'missing-registry', 'lead-handoff', 'routine-ownership', 'new-bot-frame', 'unset-registry']) {
    assert.ok(evals.some((entry) => entry.name === name), name);
  }
});
