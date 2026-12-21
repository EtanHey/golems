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

test('leads hand off to orc, which addresses direct arms and relays other asks', () => {
  for (const file of ['SKILL.md', 'workflows/ask.md']) {
    const text = read(file).replace(/\s+/g, " ");
    assert.match(text, /Only orc sends/);
    assert.match(text, /A lead posts its full ask to orc/);
    assert.match(text, /Orc writes the full ask.*orc thread or the orc inbox/i);
    assert.match(text, /For an arm whose `reached_via` indicates a direct route, orc addresses the heading to that arm/);
    assert.match(text, /direct.*arm's handle from the registry/i);
    assert.match(text, /other bot.*orchestrator bot relays/i);
    assert.match(text, /no repeat sends/i);
  }
});

test('gang-link delivers the pointer and logs every ask with the orchestrator bot', () => {
  for (const file of ['SKILL.md', 'workflows/ask.md']) {
    const text = read(file).replace(/\s+/g, " ");
    assert.match(text, /gang-link workflow delivers a pointer/i, file);
    assert.match(text, /orchestrator bot receives a log copy of every ask/i, file);
    assert.match(text, /missing route files.*skipped without failing.*delivered later/i, file);
    assert.match(text, /leads and this skill never call a webhook/i, file);
    assert.doesNotMatch(text, /no webhook pointer is needed/i, file);
  }
});

test('only a matching answer from the addressed bot in the orc inbox or thread proves acted', () => {
  for (const file of ['SKILL.md', 'workflows/ask.md']) {
    const text = read(file).replace(/\s+/g, " ");
    assert.match(text, /ACTED only when the addressed bot answers in the orc inbox or thread and the answer matches the item/);
    assert.match(text, /HTTP 200 confirms receipt only/);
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
  assert.match(text, /`reached_via` records whether a bot uses a direct route or a relay through the orchestrator bot/);
  assert.match(text, /missing.*stop.*ask orc/i);
  assert.match(text, /never read.*transcript.*payload/i);
});

// A line that starts with an orc fleet heading would wake the bot if copied into the inbox.
const headingStart = /^[ \t>]*#{3}[ \t]*@?orc[ \t]*(?:->|→|=>|⟶)/;

test('the wake heading format is described in words, never written as a heading line', () => {
  for (const file of ['SKILL.md', 'workflows/ask.md']) {
    const text = read(file).replace(/\s+/g, " ");
    assert.match(text, /starts with the fleet heading/i, file);
    assert.match(text, /three hashes, the word orc, the arrow, the destination's handle .*with an at sign, a dash, the time, then a one-line ask/i, file);
    assert.match(text, /Only orc writes (that|the) heading line/, file);
    assert.match(text, /Naming the bot in prose does not wake it/, file);
  }
  const files = execFileSync('git', ['ls-files', '--', prefix], gitOptions).trim().split('\n');
  for (const file of files) {
    const text = read(file.slice(prefix.length));
    const lines = text.split('\n');
    if (file.endsWith('.json')) {
      JSON.stringify(JSON.parse(text), (key, value) => {
        if (typeof value === 'string') lines.push(...value.split('\n'));
        return value;
      });
    }
    for (const line of lines) assert.doesNotMatch(line, headingStart, `${file}: a line starts with an orc fleet heading`);
  }
  for (const line of readFileSync(new URL('scripts/tests/grokbot-contract.test.mjs', repoRoot), 'utf8').split('\n')) {
    assert.doesNotMatch(line, headingStart, 'contract test: a line starts with an orc fleet heading');
  }
});

test('secrets stay by file reference only in the skill and the relay workflow', () => {
  for (const file of ['SKILL.md', 'workflows/ask.md']) {
    const text = read(file).replace(/\s+/g, " ");
    assert.match(text, /Secrets are passed by file reference only/, file);
    assert.match(text, /never read secret contents into a transcript or put them in a payload/i, file);
  }
  const evals = JSON.parse(read('evals/evals.json'));
  const entry = evals.find((e) => e.name === 'secret-by-reference');
  assert.ok(entry, 'secret-by-reference eval');
  assert.match(entry.description, /file reference only/);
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
    'd = YAML.load_file(ARGV[0]); puts JSON.generate(d.values_at("forbidden_classes", "push_patterns"))',
    fileURLToPath(new URL('scripts/publish-boundary-policy.yaml', repoRoot))], { encoding: 'utf8' }));
  const [treeRules, pushRules] = policy;
  assert.ok(treeRules['private-structure'].patterns.length > 0);
  const files = execFileSync('git', ['ls-files', '--', prefix], gitOptions).trim().split('\n');
  files.push('scripts/tests/grokbot-contract.test.mjs');
  for (const file of files) {
    const text = file.startsWith(prefix) ? read(file.slice(prefix.length)) : readFileSync(new URL(file, repoRoot), 'utf8');
    for (const rules of [treeRules, pushRules]) {
      for (const [name, rule] of Object.entries(rules)) {
        if (!Object.hasOwn(rule, 'patterns')) continue;
        assert.ok(Array.isArray(rule.patterns) && rule.patterns.length > 0, name);
        // Push source patterns can use lookaheads. The tree matcher uses ERE.
        const usePerl = rules === pushRules;
        for (const pattern of rule.patterns) {
          assert.equal(typeof pattern, 'string', name);
          const args = usePerl
            ? ['-e', 'my $pattern = shift; my $re = qr/$pattern/i; while (<STDIN>) { exit 0 if /$re/ } exit 1;', '--', pattern]
            : ['-E', '-i', '-q', '--', pattern];
          const result = spawnSync(usePerl ? 'perl' : 'grep', args, { input: text, encoding: 'utf8', env: { ...process.env, LC_ALL: 'C' } });
          assert.ifError(result.error);
          assert.equal(result.status, 1, `${file}: ${name} must have no matches (scanner status ${result.status})`);
        }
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
  for (const name of ['named-command', 'named-collector', 'named-relay', 'unnamed-scout', 'github-control', 'no-repeat-send', 'receipt-is-not-acted', 'no-routine-request', 'public-boundary', 'missing-registry', 'lead-handoff', 'routine-ownership', 'new-bot-frame', 'unset-registry', 'gang-link-delivers-pointer', 'secret-by-reference', 'heading-wakes-not-prose', 'orc-addresses-arm-directly', 'orc-relays-other-bot']) {
    assert.ok(evals.some((entry) => entry.name === name), name);
  }
});
