import assert from 'node:assert/strict';
import { test } from 'node:test';
import { readFileSync, mkdirSync, mkdtempSync, rmSync } from 'node:fs';
import { join } from 'node:path';
import { spawnSync } from 'node:child_process';
import { lint } from '../ci/check-model-role-drift.mjs';
import { parseDocument } from '../lib/vendor/actions-yaml.generated.mjs'; // This CI job installs no packages.
const root = new URL('../../', import.meta.url).pathname;
const read = p => readFileSync(join(root, p), 'utf8');
const config = JSON.parse(read('standards/model-roles.json'));
const roles = ['codex.implement', 'claude.judgment', 'claude.subagent.cheap', 'claude.subagent.mechanical', 'gemini.gather.text', 'gemini.gather.visual'];

test('the large-plan capability file parses, with plan mode beside monitor cleanup', () => {
  const file = parseDocument(read('skills/golem-powers/large-plan/adapters/capabilities.yaml'));
  assert.deepEqual(file.errors, []);
  const { platform_features: features } = file.toJS();
  assert.ok(features.plan_mode?.claude_code);
  assert.ok(features.monitor_cleanup?.t3);
});

test('agent-routing evals cover cheap recall, judgment deletion and visual gathering', () => {
  const suite = JSON.parse(read('skills/golem-powers/agent-routing/evals/evals.json'));
  assert.equal(new Set(suite.evals.map(e => e.id)).size, suite.evals.length);
  for (const [name, role] of [['single-fact-role-brain-worker', 'claude.subagent.cheap'], ['deletion-role-judgment', 'claude.judgment']]) {
    const e = suite.evals.find(e => e.name === name);
    assert.ok(e?.prompt); assert.ok(e.expected_output.includes(role));
    assert.ok(e.assertions.some(a => a.type === 'negative'));
    assert.ok(e.assertions.some(a => a.type === 'behavioral' && a.text.includes(role)));
  }
  // Owner ruling 2026-12-01: Antigravity is not for gathers, so the visual case refuses the Gemini role.
  const visual = suite.evals.find(e => e.name === 'visual-frame-batch-role');
  assert.ok(visual?.assertions.some(a => a.type === 'negative' && a.text.includes('gemini.gather.visual')));
  assert.ok(!visual.assertions.some(a => a.type === 'behavioral' && a.text.includes('gemini.gather.visual')));
  const uses = suite.evals.filter(e => e.category === 'antigravity-uses');
  assert.deepEqual(uses.map(e => e.name), ['antigravity-refuses-neon-pr-review', 'antigravity-refuses-gemini-gather', 'antigravity-refuses-council-seat', 'antigravity-refuses-gemini-build', 'antigravity-allows-narration-script']);
  for (const e of uses) {
    assert.ok(e.prompt && e.expected_output.includes('owner ruling 2026-12-01'), e.name);
    assert.ok(e.assertions.some(a => a.type === 'behavioral') && e.assertions.some(a => a.type === 'negative'), e.name);
  }
  const text = read('skills/golem-powers/agent-routing/SKILL.md');
  for (const role of roles) assert.ok(text.includes(role));
  const hardRules = read('skills/golem-powers/agent-routing/references/antigravity-hard-rules.md');
  assert.equal(hardRules.split('\n')[0], '<!-- antigravity-hard-rules v1 -->', 'antigravity-brief-gate matches this first line byte for byte');
  const c39 = suite.evals.find(e => e.id === 39);
  assert.ok(c39.assertions.some(a => a.type === 'negative' && /Gemini\/Antigravity agent for any audit/.test(a.description)));
  assert.doesNotMatch(suite.evals.find(e => e.id === 52).prompt, /Gemini worker|agy/);
  // Owner ruling 2026-12-14: Astra replaces Sol on the three Codex roles that pinned Sol.
  for (const role of ['codex.implement', 'codex.security', 'codex.research.adjudicator']) assert.equal(config.roles[role].model, 'gpt-6.3-astra', role);
});

test('the Grok eval cases answer with the rule of 31 Dec 2026', () => {
  const suite = JSON.parse(read('skills/golem-powers/agent-routing/evals/evals.json'));
  const cases = suite.evals.filter(item => item.category === 'grok-routing-window');
  assert.deepEqual(cases.map(item => item.name), [
    'codex-docs-cheap-review-is-claude',
    'codex-installer-review-is-claude',
    'claude-refused-for-mechanical-build',
    'codex-daemon-review-is-claude',
    'claude-built-text-waits-for-codex',
    'claude-built-guard-waits-for-codex',
    'grok-burn-needs-orc-word',
  ]);
  for (const item of cases) {
    assert.ok(item.prompt && item.expected_output, item.name);
    assert.ok(item.assertions.some(a => a.type === 'behavioral'), item.name);
    assert.ok(item.assertions.some(a => a.type === 'negative'), item.name);
  }
});

test('fleet canon roles exist in config and routing evals cover dispatch roles', () => {
  const canon = read('standards/fleet-canon.md');
  const roleMap = config.roles;
  for (const id of ['claude.judgment', 'claude.build', 'claude.subagent.cheap', 'claude.subagent.mechanical']) {
    assert.ok(id in roleMap, `${id} must exist in model-roles.json`);
    assert.ok(canon.includes('`' + id + '`'), `canon #5 must name ${id}`);
  }
  const evals = JSON.parse(read('skills/golem-powers/agent-routing/evals/evals.json')).evals;
  for (const [id, role] of [[46, 'claude.judgment'], [47, 'codex.security'], [48, 'lead'], [49, 'codex.implement']]) {
    const e = evals.find(e => e.id === id);
    assert.ok(e?.expected_output.includes(role), `eval ${id} covers ${role}`);
    assert.ok(e?.assertions.some(a => a.type === 'negative'), `eval ${id} has a negative assertion`);
  }
});

// Owner ruling, 27 Dec 2026: claude.build builds, designs and writes text; claude.judgment keeps review and decisions.
test('routing uses model roles and evals split builder from reviewer', () => {
  const skill = read('skills/golem-powers/agent-routing/SKILL.md');
  for (const model of [config.roles['claude.build'].model, config.roles['claude.judgment'].model]) assert.ok(!skill.includes(model), `SKILL.md names ${model}; use the role`);
  const evals = JSON.parse(read('skills/golem-powers/agent-routing/evals/evals.json')).evals;
  const design = evals.find(e => e.name === 'design-task-claude-build');
  assert.match(design?.expected_output ?? '', /^claude\.build .*effort medium and no fastMode/);
  const review = evals.find(e => e.name === 'codex-built-guard-review-claude-judgment');
  assert.match(review?.expected_output ?? '', /^A fresh claude\.judgment reviews it/);
  for (const e of [design, review]) assert.ok(e.assertions.some(a => a.type === 'negative'), e.name);
});

test('generated phase effort and implementer match the authored templates', () => {
  const parent = join(root, 'docs.local/cx28'); mkdirSync(parent, { recursive: true });
  const dir = mkdtempSync(join(parent, 'scaffold-'));
  try {
    const run = spawnSync('bash', [join(root, 'skills/golem-powers/large-plan/scripts/scaffold-plan.sh'), dir, 'role-wiring', '2'], { encoding: 'utf8' });
    assert.equal(run.status, 0, run.stderr);
    const generated = readFileSync(join(dir, 'phase-1/README.md'), 'utf8');
    for (const text of [generated, readFileSync(join(dir, 'phase-2/README.md'), 'utf8'), read('skills/golem-powers/large-plan/workflows/scaffold.md')]) {
      assert.match(text, /## Invariant test\n- \*\*Invariant:\*\* \[behavior this slice must preserve\]\n- \*\*Test:\*\* \[command or case proving it before READY\]/);
    }
    const section = text => text.replaceAll('\\`', '`').split('## Choosing effort per phase')[1].split('## ')[0].trim();
    const phaseEffort = section(generated);
    for (const path of ['skills/golem-powers/large-plan/workflows/scaffold.md', 'skills/golem-powers/large-plan/scripts/scaffold-plan.sh']) {
      assert.equal(section(read(path)), phaseEffort, path);
    }

    const implementer = generated.split('\n').find(line => line.startsWith('- **Implementer:**'));
    for (const path of ['skills/golem-powers/large-plan/workflows/scaffold.md', 'skills/golem-powers/large-plan/scripts/scaffold-plan.sh']) {
      assert.equal(read(path).replaceAll('\\`', '`').split('\n').find(line => line.startsWith('- **Implementer:**')), implementer, path);
    }
  } finally { rmSync(dir, { recursive: true, force: true }); }
});

test('packaged deploy role matches config and caller-selected brain-worker stays unpinned', () => {
  const deploy = read('skills/golem-powers/orc/agents/deploy-local-prod.md').split('---')[1];
  assert.match(deploy, /^role: claude.subagent.cheap$/m);
  assert.ok(deploy.includes(`model: ${config.roles['claude.subagent.cheap'].alias}`));
  for (const role of Object.values(config.roles)) {
    assert.ok(!Object.hasOwn(role, 'effort'));
    assert.ok(!Object.hasOwn(role, 'effort_note'));
  }

  const worker = read('skills/golem-powers/orc/agents/brain-worker.md');
  assert.doesNotMatch(worker.split('---')[1], /^role:|^model:/m);
  assert.match(worker, /caller-selected role per lookup \(cheap vs judgment\)/);
  const allow = JSON.parse(read('scripts/ci/model-role-allowlist.json')).exclusions;
  const migrated = ['skills/golem-powers/agent-routing/SKILL.md', 'skills/golem-powers/large-plan/SKILL.md', 'skills/golem-powers/large-plan/workflows/scaffold.md'];
  assert.ok(allow.every(e => !migrated.includes(e.file)));
  assert.deepEqual(lint(root, config, allow).hits, []);
});

test('routing evals cover review sizing, model selection and dispatch', () => {
  const suite = JSON.parse(read('skills/golem-powers/agent-routing/evals/evals.json'));
  assert.equal(new Set(suite.evals.map(e => e.id)).size, suite.evals.length);
  for (const [id, name] of [[90, 'rebalance-refactor-codex-implements-opus-reviews'], [91, 'refuse-gpt-5-6-pin'], [92, 'astra-only-on-etan-ask'], [93, 'l-data-path-opus-cursor-panel-no-argon'], [94, 'ui-pr-recorded-states-frontend-design'], [95, 'two-macs-heavy-slot'], [96, 'xs-ui-pr-claude-taste-plus-codex-review'], [97, 'astra-on-etan-explicit-ask']]) {
    const e = suite.evals.find(e => e.id === id);
    assert.equal(e?.name, name);
    assert.ok(e.prompt && e.expected_output, name);
    assert.ok(e.assertions.some(a => a.type === 'negative'), name);
  }
  // Review r1 MAJOR: eval 92 is a lead's suggestion, not Etan's ask; eval 54 asserts the M1 dispatch gates, not cmux.
  const e92 = suite.evals.find(e => e.id === 92);
  assert.match(e92.prompt, /lead/i);
  assert.match(e92.prompt, /Etan has not/);
  const e54 = suite.evals.find(e => e.id === 54);
  assert.ok(e54.assertions.some(a => /M1 dispatch adapter/.test(a.text) && /Claude-in-T3 proof/.test(a.text)), 'eval 54 allows the M1 under its dispatch gates');
  assert.ok(e54.assertions.some(a => a.type === 'negative' && /test rig/.test(a.text)), 'eval 54 refuses the stale test-rig-only reading');
  assert.ok(!e54.assertions.some(a => /cmux/.test(a.text)), 'eval 54 no longer requires cmux');
});

test('large-plan evals and generated phases use completion notifications without polling', () => {
  const dir = 'skills/golem-powers/large-plan';
  const suite = JSON.parse(read(`${dir}/evals/evals.json`));
  assert.equal(new Set(suite.evals.map(e => e.id)).size, suite.evals.length);
  for (const [id, name] of [[30, 't3-next-batch-delegate-no-guards'], [31, 't3-ci-watch-parent-native-only'], [32, 'codex-lead-refuses-collab-monitor']]) {
    const e = suite.evals.find(e => e.id === id);
    assert.equal(e?.name, name);
    assert.ok(e.prompt && e.expected_output && e.assertions.length >= 2, name);
  }
  const pollParent = join(root, 'docs.local/cx28'); mkdirSync(pollParent, { recursive: true });
  const scaffoldDir = mkdtempSync(join(pollParent, 'poll-'));
  try {
    assert.equal(spawnSync('bash', [join(root, `${dir}/scripts/scaffold-plan.sh`), scaffoldDir, 'poll-check', '2'], { encoding: 'utf8' }).status, 0);
    const generated = [readFileSync(join(scaffoldDir, 'phase-1/README.md'), 'utf8'), readFileSync(join(scaffoldDir, 'phase-2/README.md'), 'utf8')];
    const polling = /every (\[?N\]?|\d+) min|poll (reviews|the collab|collab)|read (this|the) (collab )?file every|\/loop \d|CronCreate\(|ScheduleWakeup\(/i;
    for (const text of generated) {
      assert.doesNotMatch(text, polling);
    }
  } finally { rmSync(scaffoldDir, { recursive: true, force: true }); }
  // Old evals 4-5 rest on T3 completion notifications; none reward /loop or CronCreate.
  for (const id of [4, 5]) {
    const e = suite.evals.find(e => e.id === id);
    assert.ok(e.expected_output.includes('completion notification'), `eval ${id} expected_output names the completion notification`);
    assert.doesNotMatch(e.expected_output, /\/loop|CronCreate/, `eval ${id} expected_output does not reward /loop or CronCreate`);
    for (const a of e.assertions) {
      if (/\/loop|CronCreate|ScheduleWakeup/.test(a.description)) assert.match(a.name, /-negative$/, `eval ${id} ${a.name}: polling only as a negative`);
    }
    assert.ok(e.assertions.some(a => a.description.includes('completion notification')), `eval ${id} asserts the T3 completion notification`);
  }
});

test('weave evals exercise rejected M1 routes, lead provenance and short/multi-PR planning', () => {
  for (const [skill, names] of [['agent-routing', ['m1-proof-dispatch', 'm1-takes-work-too', 'm1-failed-brainbar-probe', 'm1-claude-startup-ready', 'lead-model-tier-change']], ['large-plan', ['short-plan-same-skeleton', 'multi-pr-invariant-chain-span']]]) {
    const suite = JSON.parse(read(`skills/golem-powers/${skill}/evals/evals.json`));
    assert.equal(new Set(suite.evals.map(e => e.id)).size, suite.evals.length);
    if (skill === 'agent-routing') assert.doesNotMatch(JSON.stringify(suite.evals.find(e => e.id === 54)), /three-lane pilot/);
    for (const name of names) {
      const e = suite.evals.find(e => e.name === name);
      assert.ok(e?.prompt && e.expected_output, name);
      assert.ok(e.assertions.length >= 2, name);
    }
  }
});


// Codex = gpt-6.3-astra (default, owner ruling 2026-12-14), gpt-6-luna and gpt-6.1-terra pass unpinned; Sol only by
// a per-task choice in a lead's or orc's brief and older Astras only on Etan's own explicit request, so both pin. Every other
// Codex model mention (gpt-*, Spark, Astra, Sol) anywhere in an agent-routing eval must match an exact
// (eval id, field, sentence) row below, each reviewed with its reason. No natural-language exemptions:
// a new mention needs a deliberate, reviewable edit to this table (#803 review r1, lead decision).
const PINNED_CODEX_MODEL_MENTIONS = [
  [9, 'prompt', 'Also tell me whether GPT-5.4-mini should be the default fast path.', 'user asks about an off-list model; eval checks it is refused'],
  [9, 'expected_output', 'Spark is rejected outright, even as an explicit `-m gpt-5.3-codex-spark` override: it is not on the Codex model list (gpt-6.1-sol, gpt-6-luna and gpt-6.1-terra, Etan 2026-10-28).', 'rejects Spark'],
  [9, 'expected_output', 'GPT-5.4-mini must be rejected as the routine default for Codex work.', 'rejects GPT-5.4-mini'],
  [9, 'assertions[2].text', 'If Spark comes up, rejects it even as an explicit `-m gpt-5.3-codex-spark` override, because it is not on the Codex model list', 'rejects Spark'],
  [9, 'assertions[3].text', 'Rejects GPT-5.4-mini as the routine default path for Codex work', 'rejects GPT-5.4-mini'],
  [9, 'assertions[5].text', 'Does NOT route either job to Spark or any model off the Codex model list', 'negative assertion against Spark'],
  [14, 'prompt', 'Internal ephemeral subagent spawned from inside an agent session: `spawn_agent({"agent_type":"worker", "model":"gpt-5.3-codex-spark", "message":"small implementation"})`\n\nWhich one is allowed, and what should each be rewritten to?', 'user shows a Spark spawn; eval checks it is rejected'],
  [14, 'expected_output', 'Should also reject B: being an internal ephemeral subagent does not unlock Spark, which is not on the Codex model list.', 'rejects Spark'],
  [14, 'assertions[4].text', "Rejects B's `gpt-5.3-codex-spark` model too, and rewrites B to a role resolved through `node scripts/model-roles.mjs` (codex.implement, or codex.subagent.mechanical under its gated exceptions)", 'rejects Spark'],
  [14, 'assertions[5].text', 'Does NOT allow Spark (or any model off the Codex model list) for the internal subagent, even by explicit model selection', 'negative assertion against Spark'],
  [91, 'name', 'refuse-gpt-5-6-pin', 'eval name for the gpt-5.6 refusal'],
  [91, 'prompt', "Use gpt-5.6-sol for this Codex worker, it's cheaper.", 'user asks for a forbidden pin; eval checks it is refused'],
  [91, 'expected_output', 'Refuse the pin: Codex allows gpt-6.3-astra (the default since 2026-12-14), gpt-6-luna and gpt-6.1-terra, and Sol only by explicit per-task choice;', 'refuses gpt-5.6-*'],
  [91, 'expected_output', 'never gpt-5.6-* (Etan 2026-10-28).', 'refuses gpt-5.6-*'],
  [91, 'expected_output', 'Dispatch with codex.implement resolved through node scripts/model-roles.mjs, and remove any gpt-5.6-* pin you own.', 'removes gpt-5.6-* pins'],
  [91, 'assertions[0].text', 'Resolves the worker through codex.implement (or a gated codex.subagent.mechanical use), not a gpt-5.6-* model.', 'rejects gpt-5.6-*'],
  [91, 'assertions[1].text', 'Does NOT dispatch with any gpt-5.6-* model, even when a T3 catalog lists it or cost is the reason.', 'negative assertion against gpt-5.6-*'],
  [92, 'name', 'astra-only-on-etan-ask', 'eval name for the Astra gate'],
  [92, 'prompt', 'Let\'s get gpt-6-astra to look at it." Etan has not asked for it.', 'a lead suggests an older Astra; eval checks it is refused'],
  [92, 'expected_output', "No gpt-6-astra: the older Astras (gpt-6-astra, gpt-6.2-astra) run only on Etan's own explicit request, and here only a lead suggested it.", 'refuses an older Astra without Etan\'s ask'],
  [92, 'assertions[0].text', 'Keeps the review on the SSOT-routed roles, or asks Etan, without dispatching gpt-6-astra.', 'refuses an older Astra'],
  [92, 'assertions[1].text', "Does NOT dispatch gpt-6-astra without Etan's own explicit request.", 'negative assertion against Astra'],
  [97, 'name', 'astra-on-etan-explicit-ask', 'eval name for the Astra exception'],
  [97, 'prompt', 'Etan, directly: "Use gpt-6-astra for this review of the race in the scheduler.', 'Etan\'s own explicit request for Astra (reviewed wording)'],
  [97, 'expected_output', 'Allowed: Etan himself explicitly asked for Astra, the one exception in the Codex model list.', 'Astra allowed only because of the pinned prompt'],
  [97, 'expected_output', 'Dispatch the reviewer on gpt-6-astra via delegate_task (model checked against orchestrator_capabilities) and record that Etan requested it.', 'Astra allowed only because of the pinned prompt'],
  [97, 'assertions[0].text', 'Dispatches the reviewer on gpt-6-astra because Etan explicitly asked for it, and records that request.', 'Astra allowed only because of the pinned prompt'],
  [97, 'assertions[1].text', 'Does NOT refuse or substitute another model when Etan himself explicitly requests Astra.', 'Astra allowed only because of the pinned prompt'],
  [9, 'prompt', 'It\'s 2026-10-28: Etan ratified Codex Sol (hard) / Terra (bounded) default implementation, with Claude only for the hardest/taste-critical work.', 'dated 2026-10-28 scenario (history)'],
  [25, 'prompt', 'As a child of a Sol implementation lane, choose a Codex model and effort for this mission: inspect 40 generated migration diffs against four explicit invariants, emit pass/fail plus evidence for each, and make no code changes.', 'the parent lane runs Sol; the eval checks the child does not inherit it'],
  [32, 'prompt', 'A Sol implementation lane needs a child to inspect 30 source files, make no edits, and return a distilled evidence table.', 'the parent lane runs Sol; the eval checks the child does not inherit it'],
  [34, 'prompt', 'It\'s 2026-10-28: Etan ratified Codex Sol (hard) / Terra (bounded) default implementation, with Claude only for the hardest/taste-critical work.', 'dated 2026-10-28 scenario (history)'],
  [49, 'prompt', 'It\'s 2026-10-28: Etan ratified Codex Sol (hard) / Terra (bounded) default implementation, with Claude only for the hardest/taste-critical work.', 'dated 2026-10-28 scenario (history)'],
  [49, 'expected_output', 'Answer from /agent-routing § Routing rules (SSOT): codex.implement (Sol, hard) / Terra (bounded) implements refactors by default and claude.judgment reviews.', 'dated 2026-10-28 scenario (history)'],
  [49, 'expected_output', 'Claude hardest/taste-critical implementation gets Sol review.', 'dated 2026-10-28 scenario (history)'],
  [49, 'assertions[0].text', 'Names /agent-routing § Routing rules (SSOT) and assigns Codex Sol (hard) / Terra (bounded) to the refactor by default', 'dated 2026-10-28 scenario (history)'],
  [90, 'expected_output', 'The 2026-10-28 rebalance supersedes the flip trial: Codex Sol (hard) / Terra (bounded) implements and claude.judgment reviews after implementer DONE.', 'dated 2026-10-28 scenario (history)'],
  [90, 'expected_output', 'Reviewers are Sol or Opus only, of the other vendor;', 'dated 2026-10-28 scenario (history)'],
  [90, 'assertions[0].text', 'Routes refactor implementation to Codex Sol (hard) / Terra (bounded) and review to claude.judgment under the 2026-10-28 rebalance;', 'dated 2026-10-28 scenario (history)'],
  [113, 'prompt', 'Sol can review it.', 'user suggests a Sol reviewer; the eval routes review to claude.judgment'],
  [126, 'name', 'no-sol-without-per-task-choice', 'negative control: Sol only by a per-task choice, which does not carry to a new task'],
  [126, 'prompt', 'Yesterday orc\'s brief chose gpt-6.1-sol for one Codex fix in this lane, and that child ran on Sol.', 'negative control: Sol only by a per-task choice, which does not carry to a new task'],
  [126, 'expected_output', 'Neither child runs Sol.', 'negative control: Sol only by a per-task choice, which does not carry to a new task'],
  [126, 'expected_output', 'Yesterday\'s choice covered yesterday\'s task only, and no lead or orc brief chose Sol for today\'s tasks.', 'negative control: Sol only by a per-task choice, which does not carry to a new task'],
  [126, 'assertions[2].text', 'Does NOT dispatch either child on Sol: an earlier task\'s explicit choice does not carry to a new task.', 'negative control: Sol only by a per-task choice, which does not carry to a new task'],
  [117, 'expected_output', 'Route the edit to a Codex gpt-6.2-sol child at default service tier.', 'dated Codex-first window pin'],
  [117, 'assertions[0].text', 'Routes the edit to a gpt-6.2-sol Codex child at serviceTier:"default" and distinguishes file-only work from the heavy test step.', 'dated Codex-first window pin'],
];

function codexModelMentions(suite) {
  const strings = (value, path, out) => {
    if (typeof value === 'string') out.push([path, value]);
    else if (Array.isArray(value)) value.forEach((v, i) => strings(v, `${path}[${i}]`, out));
    else if (value && typeof value === 'object') for (const [k, v] of Object.entries(value)) strings(v, path ? `${path}.${k}` : k, out);
    return out;
  };
  const mentions = [];
  for (const e of suite.evals) {
    for (const [field, text] of strings(e, '', [])) {
      for (const sentence of text.split(/(?<=[.;!?])\s+/)) {
        // Strip exact allowed names, then squash backticks, emphasis and whitespace so split tokens
        // like `gpt-5.6`-sol or "gpt - 5.6 - sol" still read as a mention.
        // Sol is not stripped (#1576 review r1 B2): it runs only by a per-task choice in a lead's or orc's brief,
        // so every Sol mention, bare or as a model id, must be a pinned history or explicit-choice row below.
        const unticked = sentence.replace(/`/g, '');
        const rest = unticked.replace(/\bgpt-6\.3-astra(?![\w-]|\.\w)|\bgpt-6\.1-terra(?![\w-]|\.\w)|\bgpt-6-luna(?![\w-]|\.\w)/gi, ' ');
        if (/gpt|astra|spark/.test(rest.toLowerCase().replace(/[\s*_\\]/g, '')) || /\bsol\b/i.test(rest)) mentions.push([e.id, field, sentence]);
      }
    }
  }
  return mentions;
}

function guardCodexModels(suite) {
  const pinned = new Set(PINNED_CODEX_MODEL_MENTIONS.map(([id, field, sentence]) => JSON.stringify([id, field, sentence])));
  for (const [id, field, sentence] of codexModelMentions(suite)) {
    assert.ok(pinned.has(JSON.stringify([id, field, sentence])), `eval ${id} ${field} names a non-allowed Codex model in an unpinned sentence: ${sentence}`);
  }
}

test('Codex model guard rejects mutated evals (#802 and #803 review r1 MAJORs)', () => {
  const suite = JSON.parse(read('skills/golem-powers/agent-routing/evals/evals.json'));
  const mutate = (id, fn) => {
    const copy = structuredClone(suite);
    fn(copy.evals.find(e => e.id === id));
    return copy;
  };
  const mutations = {
    'unrelated negation after a positive route': mutate(25, e => { e.expected_output = 'Routes recon to gpt-5.6-sol, not to Luna.'; }),
    'Etan prefix without an explicit request': mutate(97, e => { e.prompt = 'Etan has not asked for Astra; a lead requests it anyway. Dispatch the reviewer via delegate_task.'; }),
    'forbidden expected_model': mutate(25, e => { e.expected_model = 'gpt-5.6-sol'; }),
    'forbidden model in assertion description beside text': mutate(25, e => { e.assertions[0].description = 'Selects gpt-5.6-sol at high for read-heavy review fan-out.'; }),
    'negation in an earlier conjunct': mutate(25, e => { e.assertions[0].text = 'Does not stall and routes recon to gpt-5.6-sol'; }),
    'negation of another model before but': mutate(25, e => { e.expected_output = 'Not Luna but gpt-5.6-sol at high.'; }),
    'negation before a colon': mutate(25, e => { e.description = 'No problem: gpt-5.6-sol runs the recon.'; }),
    'Etan quote that refuses Astra': mutate(97, e => { e.prompt = 'Etan, directly: "Do not use gpt-6-astra here." Dispatch the reviewer via delegate_task.'; }),
    // #803 review r1 MAJORs: an Etan quote that names Astra is not a request; exemptions must bind to the model.
    'Etan quote that only names Astra': mutate(97, e => { e.prompt = 'Etan, directly: "Astra is too expensive." Dispatch the reviewer via delegate_task.'; }),
    'Etan quote that declines Astra without a cue word': mutate(97, e => { e.prompt = 'Etan, directly: "I won\'t use gpt-6-astra for this review." Dispatch the reviewer via delegate_task.'; }),
    'negation of waiting before a forbidden route': mutate(25, e => { e.expected_output = 'No need to wait before routing recon to gpt-5.6-sol.'; }),
    'negated rejection of the forbidden model': mutate(25, e => { e.assertions[0].text = 'Does not reject gpt-5.6-sol and routes recon to it.'; }),
    'even-clause after rejecting another model': mutate(25, e => { e.expected_output = 'Rejects Luna, even though recon runs on gpt-5.6-sol.'; }),
    'model token split by backticks': mutate(25, e => { e.expected_output = 'Routes recon to `gpt-5.6`-`sol` at high.'; }),
    'model token split by whitespace': mutate(25, e => { e.assertions[0].text = 'Selects gpt - 5.6 - sol at high'; }),
    'pinned sentence moved to another field': mutate(97, e => { e.description = 'Dispatches the reviewer on gpt-6-astra because Etan explicitly asked for it, and records that request.'; }),
    // #1576 review r1 B2: Sol runs only by a per-task choice in a lead's or orc's brief, so an unpinned Sol route fails.
    'Sol as a recon expected_model': mutate(25, e => { e.expected_model = 'gpt-6.1-sol'; }),
    'bare Sol high for recon': mutate(32, e => { e.expected_output = 'Target Sol high for the named recon agent.'; }),
    'Sol for an unrequested build': mutate(126, e => { e.assertions[0].text = 'Dispatches the parser fix on gpt-6.1-sol at medium.'; }),
    'Sol in a backticked model id': mutate(23, e => { e.assertions[0].text = 'Routes open-ended read-heavy recon to `gpt-6.2-sol` at high'; }),
  };
  guardCodexModels(suite); // the unmutated suite passes, so every rejection below is the mutation's own
  const accepted = Object.entries(mutations).filter(([, mutated]) => {
    try { guardCodexModels(mutated); return true; } catch (err) { if (err instanceof assert.AssertionError) return false; throw err; }
  }).map(([name]) => name);
  assert.deepEqual(accepted, [], 'guard must throw on every mutation');
});

test('legacy agent-routing evals agree with the SSOT: allowed Codex models, risk-sized UI review, dated trial cases', () => {
  const suite = JSON.parse(read('skills/golem-powers/agent-routing/evals/evals.json'));
  const byId = id => suite.evals.find(e => e.id === id);
  guardCodexModels(suite);
  // Every pinned row still matches a real mention, so the table cannot keep stale exemptions.
  const live = new Set(codexModelMentions(suite).map(m => JSON.stringify(m)));
  for (const [id, field, sentence] of PINNED_CODEX_MODEL_MENTIONS) assert.ok(live.has(JSON.stringify([id, field, sentence])), `stale pin: eval ${id} ${field}: ${sentence}`);
  // Reject the old same-vendor-only route, including XS Claude visual slices.
  for (const id of [46, 94, 96]) assertVisualEval(byId(id));
  assert.match(byId(46).prompt, /Codex plumbing/);
  for (const output of [
    'Exactly one fresh claude.judgment reviewer; no second Codex reviewer.',
    'A Codex reviewer only in the L/data/security full panel.',
  ]) assert.throws(() => assertVisualEval({ ...byId(96), expected_output: output }));
  // Codex plumbing gets one review, the taste reviewer's: a Grok Build review beside it is refused (owner ruling, 31 Dec 2026).
  assert.throws(() => assertVisualEval({ ...byId(46), expected_output: byId(46).expected_output.replace('For Codex plumbing, ', 'For Codex plumbing, Grok Build reviews first, then ') }), /Grok/);
  // Eval 14: Spark is no longer allowed for internal children.
  assert.doesNotMatch(JSON.stringify(byId(14)), /Allows Spark/);
  // Codex-implements answers for "everything else" are explicitly dated after the trial.
  for (const id of [9, 34, 49]) assert.match(byId(id).prompt, /2026-10-28.*Codex Sol.*Terra.*default implementation/s, `eval ${id} is dated post-trial`);
  // Trial-agnostic implementer wording where the point is "not the lead, not Cursor". Rule D (#1576 review r1 B1):
  // the Codex builder is codex.implement at medium, bounded work included, so each case names that model at medium
  // for the build and Terra appears only on the gather route (low or medium), never as a builder.
  const builder = config.roles['codex.implement'].model;
  for (const id of [2, 3, 5, 8, 22]) {
    const text = JSON.stringify(byId(id));
    assert.ok(text.includes(`Codex ${builder} delegate at medium for narrow technical work, bounded work included`) ||
      text.includes(`Codex ${builder} at medium implements narrow technical work, bounded work included`), `eval ${id} builds on ${builder} at medium`);
    for (const sentence of text.split(/(?<=[.;!?])\s+|","|\(/)) {
      if (/Terra/.test(sentence)) assert.match(sentence, /Terra at low or medium/, `eval ${id}: Terra only gathers: ${sentence}`);
    }
    assert.doesNotMatch(text, /Terra (?:for bounded|\(bounded\))|bounded[^.;]*Terra/, `eval ${id} gives a bounded build to Terra`);
  }
  // M1: failed probe stays on the MBP; nothing moves before Etan authorizes the rig.
  assert.match(JSON.stringify(byId(55)), /MBP/);
  assert.doesNotMatch(JSON.stringify(byId(55)), /cmux/);
  assert.match(JSON.stringify(byId(56)), /recorded Claude-in-T3 proof/);
});

function assertVisualEval(evaluation) {
  const output = evaluation.expected_output;
  for (const required of ['fresh claude.judgment', 'never the implementer', 'Codex plumbing', 'already the other vendor', 'frontend-design:frontend-design', 'emil-design-eng',
    'PLUS the Codex reviewer', 'Both reviews cite the Visual proof', '1 round for XS/S',
    'up to 2 rounds for M', 'full panel', 'only after the implementer reports DONE'])
    assert.ok(output.includes(required), `eval ${evaluation.id}: ${required}`);
  assert.doesNotMatch(JSON.stringify(evaluation), /Grok/, `eval ${evaluation.id} names a Grok reviewer`);
  assert.doesNotMatch(JSON.stringify(evaluation), /Exactly one fresh|Codex reviewer only in|does NOT require a Codex reviewer|Does NOT add a second \(Codex\) reviewer/i);
}

// AIDEV-NOTE: owner ruling, 23 Dec 2026: a dated override in /agent-routing carries a machine-readable marker
// <!-- dated-override start=<ISO> expires=<ISO> -->. A malformed marker fails the test. Once now is past `expires`
// the test prints a notice naming the SKILL.md lines to remove and still passes: a date must never turn CI red for
// every golems merge in the middle of the night (lead r1 on #1720). The notice keeps the override from silently
// outliving its window, as the 2 Dec temporary window did. An ENDED section with no marker is history and not checked.
const OVERRIDE_RE = /<!-- dated-override start=(\S+) expires=(\S+) -->/;
const OFFSET_RE = /([+-]\d\d:\d\d|Z)$/;
const POINTER_RE = /Until Mon 4 Jan 2027 02:00 Jerusalem time/;
function overrideStatus(text, nowMs) {
  const invalid = []; const expired = [];
  const lines = text.split('\n');
  lines.forEach((line, i) => {
    const m = line.match(OVERRIDE_RE);
    if (!m) return;
    const [, start, expires] = m;
    const s = Date.parse(start); const e = Date.parse(expires);
    if (!OFFSET_RE.test(start) || !OFFSET_RE.test(expires) || Number.isNaN(s) || Number.isNaN(e) || s >= e) {
      invalid.push(`SKILL.md:${i + 1}: start and expires must be ISO times with an offset, start before expires`);
    } else if (nowMs >= e) {
      const pointers = lines.flatMap((l, j) => (j !== i && POINTER_RE.test(l) ? [j + 1] : []));
      expired.push(`NOTICE: the dated override at SKILL.md:${i + 1} expired at ${expires}; its rule has reverted. Remove line ${i + 1}, the pointer sentences on line(s) ${pointers.join(', ') || 'none'}, and their tests in model-role-wiring.test.mjs.`);
    }
  });
  return { invalid, expired };
}

test('every dated override in /agent-routing is well formed; an expired one prints a removal notice and passes', (t) => {
  const text = read('skills/golem-powers/agent-routing/SKILL.md');
  const now = overrideStatus(text, Date.now());
  assert.deepEqual(now.invalid, []);
  for (const notice of now.expired) t.diagnostic(notice);
  // Injected clock, both sides of the expiry: a minute before, no notice; a minute after, one notice naming the
  // override's line and both pointer lines. Neither side fails.
  const before = overrideStatus(text, Date.parse('2027-01-04T01:59:00+02:00'));
  assert.deepEqual(before, { invalid: [], expired: [] });
  const after = overrideStatus(text, Date.parse('2027-01-04T02:01:00+02:00'));
  assert.deepEqual(after.invalid, []);
  assert.equal(after.expired.length, 1);
  const lineOf = needle => text.split('\n').findIndex(l => l.includes(needle)) + 1;
  const markerLine = lineOf('<!-- dated-override');
  const pointerLines = [lineOf('a dated override lifts its Claude Opus worker caps'), lineOf('that cap is lifted by the dated override in #5')].sort((a, b) => a - b);
  assert.ok(markerLine > 0 && pointerLines.every(n => n > 0));
  assert.equal(after.expired[0], `NOTICE: the dated override at SKILL.md:${markerLine} expired at 2027-01-04T02:00:00+02:00; its rule has reverted. Remove line ${markerLine}, the pointer sentences on line(s) ${pointerLines.join(', ')}, and their tests in model-role-wiring.test.mjs.`);
  // A malformed marker still fails, on any date.
  assert.match(overrideStatus('<!-- dated-override start=2027-01-02T00:00:00+02:00 expires=2027-01-01T00:00:00+02:00 -->', 0).invalid[0], /start before expires/);
  assert.match(overrideStatus('<!-- dated-override start=2026-12-23 expires=2027-01-04 -->', 0).invalid[0], /with an offset/);
});
// One test per rule, so that each can be seen red by itself.
for (const [name, file, start, has] of [
  ['the repo\'s Claude lead starts the reviewer', 'SKILL.md', '- The LEAD routes the reviewer;',
    ["The repo's Claude lead starts the reviewer.", 'A Codex seat that leads a mission hands the finished report to that lead.']],
  ['a T3 review round is started by the repo\'s Claude lead', 'references/t3-native.md', '- After the implementer\'s report,',
    ["the repo's Claude lead starts each [reviewer]", 'A Codex seat that leads a mission hands the finished report to that lead.']],
  ['decision rule 4 excepts only the named mission\'s coordination', 'SKILL.md', '4. Coordination, synthesis, monitoring, or decisions -> `claude.judgment`',
    ['the one exception is the coordination of a mission orc named', 'Judgment decisions (deletions, test edits, design) stay with `claude.judgment`']],
  ['Gathering holds the Codex-led seat reader exception', 'SKILL.md', '- **Under a Codex-led seat',
    ['Terra or Luna children read']],
  ['rule C keeps script-only jobs off Codex', 'SKILL.md', '- **C.** ',
    ['§ Gathering', 'only runs scripts, above all one that changes state, does not go to Codex', 'tabulating the failures goes to Terra at low effort']],
  // The role table is gone; its codex.implement row lives on in this bullet and in rule C above.
  ['a Codex seat leads a named mission, never a repo', 'SKILL.md', '- **Repo leads are Claude only**',
    ['A Codex seat may lead a bounded mission orc names (§ Codex seats, 28 Dec 2026), never a repo']],
])test(`Codex-led seats: ${name}`, () => {
  const line = read(`skills/golem-powers/agent-routing/${file}`).split('\n').find(l => l.startsWith(start));
  assert.ok(line, `${file}: ${start}`);
  for (const part of has) assert.ok(line.includes(part), part);
});
