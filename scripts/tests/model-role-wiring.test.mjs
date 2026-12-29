import assert from 'node:assert/strict';
import { test } from 'node:test';
import { readFileSync, mkdirSync, mkdtempSync, rmSync } from 'node:fs';
import { join } from 'node:path';
import { spawnSync, execSync } from 'node:child_process';
import { lint } from '../ci/check-model-role-drift.mjs';
const root = new URL('../../', import.meta.url).pathname;
const read = p => readFileSync(join(root, p), 'utf8');
const config = JSON.parse(read('standards/model-roles.json'));
const roles = ['codex.implement', 'claude.judgment', 'claude.subagent.cheap', 'claude.subagent.mechanical', 'gemini.gather.text', 'gemini.gather.visual'];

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
  // Owner ruling 2026-12-01: the Antigravity uses replace the Neon judgment tier; no line grants Neon a role. Owner
  // ruling 2026-12-16 adds a fourth: Neon's read-only design review for the public websites sprint, beside the code
  // reviewer and never counted as the other-vendor review. Owner ruling 21 Dec 2026 adds a fifth: Neon as a hold-only
  // third voice on a PR that matters; its concern holds the merge, it is never a review, and its copy loses em dashes.
  // The six uses and who may run them stay in SKILL.md; each use's full limits live in references/antigravity-uses.md
  // and the scheduled-run usage checks in references/scheduled-tasks.md. SKILL.md must send the reader to both.
  const section = text.split('### Antigravity (Neon/Gemini)')[1]?.split('\n### ')[0];
  assert.ok(section, '§ Antigravity (Neon/Gemini) is required');
  for (const rule of ['references/antigravity-uses.md', 'references/antigravity-hard-rules.md', '| 4 | Design review for the public websites sprint | Neon only |', '| 5 | A hold-only third voice on a PR that matters', '| 6 | A throwaway proof of a speed-up |',
    'never counts as the required other-vendor review', 'its concern blocks the merge until the lead answers it', 'never pushed, never a PR, never merged']) assert.ok(section.includes(rule), rule);
  const antigravity = section + read('skills/golem-powers/agent-routing/references/antigravity-uses.md');
  const scheduled = read('skills/golem-powers/agent-routing/references/scheduled-tasks.md');
  assert.match(text.split('## T3-native dispatch')[1].split('\n## ')[0], /references\/scheduled-tasks\.md/);
  for (const use of ['orchestrator shadow seats', 'Narration script writing', "tokenlayer dashboard's UI", 'no code review, no build, no council seat, no lead seat, no gather, no recon', 'waits for an eligible other-vendor reviewer',
    'Antigravity has six uses only', 'Design review for the public websites sprint (Gemini 4 Neon only', 'The lead of the public websites sprint dispatches it', 'cites the PR\'s visual proof', 'it writes nothing and builds nothing', 'It never counts as the required other-vendor review', 'carries them in read-only form', 'Use 4 is the only review Antigravity does',
    'A hold-only third voice on PRs that matter (Gemini 4 Neon only', 'Neon can only HOLD the PR: a concern it raises blocks the merge until the lead answers it', 'It never counts as a review and never replaces the other-vendor reviewer', 'long dashes (em dashes) stripped before use', 'use 5 is a hold, not a review']) assert.ok(antigravity.includes(use), use);
  assert.doesNotMatch(antigravity, /four uses/, 'no line still counts four Antigravity uses');
  // Owner ruling, 23 Dec 2026 adds a sixth: Neon may build and test a throwaway proof of a speed-up. It is never
  // pushed or merged, the real build follows the table, and the brief gate lets only this use name a build command.
  // Lead r1 on #1720: Neon MAY build a proof; the normal builders may too. All three eval answers read "Gemini 4 Neon
  // only" as exclusive, so the heading names Neon as the only Gemini model and the body says others may build one.
  assert.doesNotMatch(antigravity, /A throwaway proof of a speed-up \(Gemini 4 Neon only/);
  for (const rule of ['A throwaway proof of a speed-up (of the Gemini models, Neon alone, `gemini.judgment`; owner ruling, 23 Dec 2026)',
    'Neon is not the only one who may: the normal builders in § Implementation and review may build a proof too',
    'the lead who owns the measured problem dispatches it, one proof at a time per lead. A baseline measurement exists first, and the proof is measured the same way',
    'on a branch that is never pushed and never opened as a PR. Nothing from it is merged or copied over as it is: the real build starts fresh and gets its normal other-vendor review',
    'no installs of any kind; no host, launch-agent or app changes; no `rm -r`. If the proof needs a package that is not there, it stops and says so',
    // Codex r1 on #1720 (BLOCKING 2): invented data only and no secret from any source, for the proof and its helpers.
    '**Data and secrets:** invented data only. It never copies, exports or samples real records, from a live store, production, a local dump or a development database. It uses no secret from any source: not a file, not the environment, not a key store, not a CLI. A proof that needs real data or a secret stops and says so.',
    'A baseline taken on real data is measured again on the proof\'s invented data, so both numbers come from the same data; where another rule asks for the real data\'s baseline, invented data wins.',
    'Each of those briefs carries the same hard rules, invented data and no secrets included',
    'invented data only (no copy or export of real records), no secret from any source (file, environment, key store or CLI), and the same rules in every cheaper child\'s brief',
    '`claude.subagent.cheap` or a small Codex model, through T3 children, never another Gemini', 'This is the only case where `claude.subagent.cheap` writes code, and that code is throwaway',
    'the baseline, the proof\'s number, how it was measured, what was left out, and the diff as text', 'checks the number by rerunning the measurement once, then removes the worktree',
    'it decides nothing, and a proof is never evidence that a change is safe',
    '`antigravity-brief-gate` lets this use, and no other, name a build command', '`This is a throwaway proof of a speed-up (Antigravity use 6).`', 'the measured baseline with its number',
    'It still refuses an install, a dev server and a secrets file in every brief',
    'Use 6\'s throwaway proof is the one exception to "no build"', 'A throwaway proof (use 6) carries them plus its own']) assert.ok(antigravity.includes(rule), rule);
  assert.match(text, /\*\*No Gemini builds \(owner ruling 2026-12-01\)\.\*\*[^\n]*The one exception for building and testing code is Neon's throwaway proof of a speed-up \(use 6/);
  assert.doesNotMatch(text, /\bfive (Antigravity )?uses\b/, 'every count of the Antigravity uses says six');
  const hardRules = read('skills/golem-powers/agent-routing/references/antigravity-hard-rules.md');
  assert.equal(hardRules.split('\n')[0], '<!-- antigravity-hard-rules v1 -->', 'antigravity-brief-gate matches this first line byte for byte');
  for (const rule of ['**A throwaway proof of a speed-up (use 6; of the Gemini models, Neon alone):**', 'never pushed and never opened as a PR', 'No installs of any kind and no app changes', 'never another Gemini',
    'Invented data only. Never copy, export or sample real records, from a live store, production, a local dump or a development database.',
    'No secret from any source: not a file, not the environment, not a key store, not a CLI.', 'its brief carries these same rules, invented data and no secrets included']) assert.ok(hardRules.includes(rule), rule);
  assert.doesNotMatch(text, /^### Neon judgment tier$/m);
  for (const grant of [/Neon holds the R4/, /Neon may review/, /a Neon thread may (also )?(hold a )?lead/, /may give Gemini 4 Neon or Hydrogen/, /Easy work goes to Antigravity Flash-high first/, /Neon \(`gemini\.judgment`\) shares that tier/]) {
    assert.doesNotMatch(text, grant, String(grant));
  }
  // Codex r1 on #1454: scheduled dispatch filters by route BEFORE usage, so Antigravity is never a fallback for
  // ineligible work; cases 39 and 52 no longer assume a Gemini audit agent or a Gemini worker.
  assert.match(scheduled, /first drop every candidate the work's route does not allow, before reading any usage/);
  assert.match(scheduled, /The Antigravity Gemini quota is never a fallback outside its six uses/);
  assert.match(text, /10\. \*\*Scheduled runs:\*\*.*Drop every candidate the route does not allow first.*A Gemini model is never a fallback outside its six uses/);
  // Codex r2 on #1671 (B2), owner ruling 21 Dec 2026: the scheduled rules scope the uses to the Gemini quota;
  // the Antigravity Claude pool follows normal Claude routing, never a Neon-only use; unknown models are refused.
  assert.match(scheduled, /A Gemini model on Antigravity \(the Antigravity Gemini quota\) is a candidate only for its six uses \(§ Antigravity \(Neon\/Gemini\)\), and only a Neon model for `public-websites-design-review` and `pr-hold-third-voice`; for `throwaway-speedup-proof`, Neon is the only Gemini candidate, and the normal builders \(Codex and Claude, on any Claude route\) stay eligible picks and fallbacks/);
  assert.match(scheduled, /A Claude model on Antigravity \(the Antigravity Claude pool\) is a candidate wherever a Claude model is under normal Claude routing, never for a Neon-only use \(owner ruling 21 Dec 2026\)\. Any other model on Antigravity is refused\./);
  assert.doesNotMatch(text + scheduled, /Antigravity is a candidate only for its (five|six) uses|never lists it, as pick or fallback/);
  assert.doesNotMatch(text + antigravity + scheduled, /\b(four|five) (Antigravity )?uses\b/, 'every count of the Antigravity uses says six');
  assert.doesNotMatch(text + scheduled, /for each candidate \(Codex: `codex`, `codex-worker`; Antigravity\)/);
  const c39 = suite.evals.find(e => e.id === 39);
  assert.ok(c39.assertions.some(a => a.type === 'negative' && /Gemini\/Antigravity agent for any audit/.test(a.description)));
  assert.doesNotMatch(suite.evals.find(e => e.id === 52).prompt, /Gemini worker|agy/);
  // The temporary routing window (orc 2026-12-02 06:59) ended at the Claude weekly reset of Fri 4 Dec 2026 21:00
  // Jerusalem time. Its section and every "follow the window when active" pointer are gone, so the standing table and
  // § Gathering are the only rule, and nothing restores the window's Sol pin or uncapped Codex fan-out.
  const t3 = read('skills/golem-powers/agent-routing/references/t3-native.md');
  assert.doesNotMatch(text + t3, /### Temporary: until a Claude weekly meter resets|§ Temporary: until a Claude weekly meter resets/);
  assert.doesNotMatch(text + t3, /temporary window|window (is )?(when )?active|Until Fri 4 Dec 2026|superseded during the temporary/i);
  const pinsBlock = text.split('### Model pins and dispatch')[1].split('\n### ')[0];
  assert.doesNotMatch(pinsBlock + t3, /pins `gpt-6\.2-sol`/, 'no Codex worker pins Sol by default');
  const topology = text.split('## Lead Topology')[1].split('\n## ')[0];
  assert.match(topology, /\*\*Concurrency:\*\* at most four Codex builders at once per lead, and up to eight Codex children while the others only read/);
  assert.doesNotMatch(topology, /as many Codex children as the work and the Mac can carry/);
  // Rules that lived only in the window section, moved into § Grok Build: what counts as core (outside the Grok
  // review route whoever built it), and the resolver/selector cutoff on cursor.grok.expires_at (still enforced).
  const grok = text.split('### Grok Build')[1]?.split('\n### ')[0];
  assert.ok(grok, '§ Grok Build is required');
  assert.match(grok, /Every core-path PR \(daemon, engine, release, installer and guards\) is outside the Grok review route, whoever built it/);
  assert.match(grok, /A non-core PR is docs, tests or small tools/);
  // While cursor.grok.expires_at is in the past, § Grok Build opens by saying the role has expired and nothing goes
  // to Grok now (the removed window section was the only place that said so; #1682 eval case 138 showed answers
  // treating Grok as usable). Its eligibility is stated once, there, and nowhere else.
  if (Date.now() >= Date.parse(config.roles['cursor.grok'].expires_at)) {
    const opening = grok.trim().split('\n\n')[0];
    assert.match(opening, /The `cursor\.grok` role expired on 4 Dec 2026.*so no work goes to Grok Build now/s, '§ Grok Build must open with the expiry');
    assert.match(opening, /apply only if the owner renews the role/);
    assert.match(grok, /It reviews non-core PRs only, and only when a review is really needed; it never builds, gathers, verifies or leads/);
    assert.doesNotMatch(text.replace(grok, ''), /Grok (Build )?(is|may|can) (an? )?(eligible|review)/i, 'no other section makes Grok a reviewer');
  }
  assert.match(grok, /The role resolver and the scheduled selector enforce that cutoff/);
  assert.match(text, /9\. \*\*Who and how many:\*\*.*go through each Mac's heavy slot \(§ Dispatch Boundaries › Two Macs\)/);
  assert.match(t3, /go through each Mac's heavy slot/);
  assert.doesNotMatch(t3, /M1 Pro runs one heavy step/);
  assert.doesNotMatch(text + t3, /at most two Codex children/i);
  // Owner ruling 2026-12-14: Astra replaces Sol on the three Codex roles that pinned Sol.
  for (const role of ['codex.implement', 'codex.security', 'codex.research.adjudicator']) assert.equal(config.roles[role].model, 'gpt-6.3-astra', role);
  assert.match(text, /instead of the judgment seat's own context/);
  assert.match(text, /high-stakes history only/);
});

test('Grok Build is scoped to T3 children and has separate docs and core review cases', () => {
  const workflow = read('skills/golem-powers/cursor-workflows/SKILL.md');
  assert.match(workflow, /^description:.*Grok Build/m);
  assert.match(workflow, /delegate_task/);
  assert.match(workflow, /fastMode:false/);
  assert.doesNotMatch(workflow, /Refuse Cursor dispatch|No Cursor in the fleet/);
  // While cursor.grok.expires_at is in the past, the skill points at the expiry and sends no work to Grok:
  // no authorized window, and no recon, gather or edit route (review only, and only if the owner renews it).
  const roles = JSON.parse(read('standards/model-roles.json'));
  if (Date.now() >= Date.parse(roles.roles['cursor.grok'].expires_at)) {
    assert.match(workflow, /The `cursor\.grok` role expired on 4 Dec 2026.*so no work goes to Grok Build now/, 'cursor-workflows must say the role expired');
    assert.match(workflow, /`\/agent-routing` § Grok Build/);
    assert.match(workflow, /If the owner renews the role, Grok Build is review-only/);
    assert.doesNotMatch(workflow, /authorized window|during its .*window/i);
    assert.doesNotMatch(workflow, /It covers recon|bounded mechanical edits|worktree isolation for edits|brief for gathers/i);
  }

  const suite = JSON.parse(read('skills/golem-powers/agent-routing/evals/evals.json'));
  const cases = suite.evals.filter(item => item.category === 'grok-routing-window');
  assert.deepEqual(cases.map(item => item.name), [
    'grok-reviews-codex-docs',
    'grok-refused-for-codex-installer',
    'claude-refused-for-mechanical-build',
  ]);
  for (const item of cases) {
    assert.ok(item.prompt && item.expected_output, item.name);
    assert.ok(item.assertions.some(a => a.type === 'behavioral'), item.name);
    assert.ok(item.assertions.some(a => a.type === 'negative'), item.name);
  }
});

test('routing SSOT owns the work table, sequential review and dispatch policy', () => {
  const skill = read('skills/golem-powers/agent-routing/SKILL.md');
  assert.ok(skill.indexOf('## Routing rules (SSOT)') < skill.indexOf('## Model roles'));
  assert.doesNotMatch(skill, /^## Review routing$/m);
  const text = skill.split('## Routing rules (SSOT)')[1]?.split('## Model roles')[0];
  assert.ok(text, 'routing SSOT section is required');
  assert.match(text, /single source of truth for fleet routing/);
  assert.match(text, /\| UX\/UI \| `claude.build` at medium \| Codex \(`codex.implement`\)/);
  assert.match(text, /\| Security \| `codex.security` at effort `high` \| `claude.judgment` \|.*`codex-security` deep scan per security PR/);
  assert.match(text, /Security effort is `high` on the interim route/); // MF-2: canon-only rule carried into the SSOT
  assert.match(text, /When Daybreak Blue returns, evaluate its first security PRs: if they show more review rounds or more defects than the prior route, flip the pair/); // MF-1
  assert.doesNotMatch(text, /Sonnet 5\.5 otherwise/);
  assert.match(text, /\| Holistic\/product work \(.*\| `claude.build` at medium \(Opus; Sonnet\/Haiku only as sub-agents for trivial wording edits\), 2026-10-29 \| Codex Astra \(`codex.implement`\) \|/);
  assert.match(text, /\| Narrow technical work \(.*\| Codex Astra at medium by default \(high with one line of why\), § Codex seats D, 2026-12-14 \| `claude.judgment` \|/);
  // Ratchets and TLC/TLA+ specs are Opus-designed and Opus-built unless tiny; this row beats "CI script" above.
  const ratchet = text.split('\n').find(line => line.startsWith('| Ratchets and TLC/TLA+ specs ('));
  assert.ok(ratchet, 'ratchet/TLA+ row is required');
  for (const clause of [/`claude.build` at medium \(Opus\) designs and builds/, /mechanical edit to an existing Opus-designed threshold or row/, /no new runner, attestation, model or invariant design/,
    /Codex Astra \(`codex.implement`\) reviews an Opus build; a fresh `claude.judgment` reviews a tiny Codex build, including design conformance/, /wins over "CI script"/, /design-conformance review and rework before merge/, /Lead Topology cap/]) assert.match(ratchet, clause);
  assert.doesNotMatch(text, /\| Everything else/);
  assert.doesNotMatch(text, /only Sol reviews a Claude implementation/);
  // RT-3: the reviewer is always the other vendor; no same-vendor review exception survives.
  assert.match(text, /The reviewer is always the other vendor\./);
  assert.doesNotMatch(text, /same-vendor (review )?exception|Sol or Opus only, whichever|Claude reviews Claude|Codex reviews Codex/i);
  assert.match(text, /only after.*implementer reports done/);
  assert.match(text, /DONE marker or report line/);
  assert.match(text, /PR head stable.*10 min.*checks finished/);
  assert.match(text, /LEAD routes the reviewer/);
  assert.match(text, /worker never starts its own/i);
  assert.match(text, /escalation path, not a gate/);
  assert.match(text, /`\/pr-loop` bot and PR reviewers are separate/);
  assert.match(text, /`\/collab-monitor`/);
  assert.match(text, /Grok Build/);
  assert.doesNotMatch(skill, /No Cursor in the fleet|Cursor is Auto-only/);
  assert.match(text, /Every Agent\/Workflow\/Task spawn pins its model explicitly/);
  assert.match(text, /claude.judgment.*1M/);
  assert.match(text, /pin is never removed/);
  assert.match(text, /Claude concurrency .*fleet canon #5 owns the numbers/);
  assert.doesNotMatch(text, /2–3 concurrent Claude dispatches/);
  const canon = read('standards/fleet-canon.md');
  assert.match(canon, /at most 5 parallel Claude lead tracks fleet-wide, normally 3-4/);
  assert.ok(canon.includes('maybe 3-5 leads parallel at a time might have to be the max? since they also use claudes for review and implementations?'));
  const roleMap = config.roles;
  for (const id of ['claude.judgment', 'claude.build', 'claude.subagent.cheap', 'claude.subagent.mechanical']) {
    assert.ok(id in roleMap, `${id} must exist in model-roles.json`);
    assert.ok(canon.includes('`' + id + '`'), `canon #5 must name ${id}`);
  }
  // Owner ruling, 27 Dec 2026: a builder counts in the same worker cap as a reviewer.
  assert.match(canon, /<=2 `claude\.judgment` \+ `claude\.build` together.*<=2 `claude\.subagent\.cheap`, <=4 `claude\.subagent\.mechanical`/s);
  assert.match(canon, /7-slot `claude\.judgment` ceiling with leads/);
  // Etan, 2026-10-31: no usage brake; tokenlayer is telemetry only.
  assert.match(canon, /No usage brake: tokenlayer `usage\.json` is telemetry only and never pauses, slows or refuses an agent/);
  for (const removed of [/<=6 weekly points per 5h window/, /five_hour\.used_pct/, />=60% no new Claude workers/,
    />=80% no Claude workers/, /used% x 300 \/ elapsed-minutes > 80/, /weekly rejection overrides five-hour/,
    /Brake on tokenlayer/, /SLOW when used%/, /STOP at >=95% used/, /counts as NO headroom/, /<=20% of the rolling 5h/]) {
    assert.doesNotMatch(canon, removed, `canon #5 must not reintroduce ${removed}`);
  }
  assert.doesNotMatch(canon, /tier->model/);
  for (const f of execSync("git ls-files 'skills/**/*.md'", { cwd: root, encoding: 'utf8' }).split('\n').filter(Boolean)) {
    assert.doesNotMatch(read(f), /canon #5[^\n]{0,80}2[-–]3|2[-–]3[^\n]{0,80}canon #5/i, `${f} restates the old 2-3 cap`);
  }
  assert.doesNotMatch(canon, /2-3 concurrent Claude dispatches/);
  assert.doesNotMatch(text, /flip back to/);
  const evals = JSON.parse(read('skills/golem-powers/agent-routing/evals/evals.json')).evals;
  for (const [id, role] of [[46, 'claude.judgment'], [47, 'codex.security'], [48, 'lead'], [49, 'codex.implement']]) {
    const e = evals.find(e => e.id === id);
    assert.ok(e?.expected_output.includes(role), `eval ${id} covers ${role}`);
    assert.ok(e?.assertions.some(a => a.type === 'negative'), `eval ${id} has a negative assertion`);
  }
});

// Owner ruling, 27 Dec 2026: claude.build builds, designs and writes text; claude.judgment keeps review and decisions.
test('no routing line gives a build to claude.judgment, and the new evals split builder from reviewer', () => {
  const skill = read('skills/golem-powers/agent-routing/SKILL.md');
  assert.doesNotMatch(skill, /`claude\.judgment`(?: \([^)]*\))? (?:or the Codex builder|still builds|designs and builds|implements)|UX\/UI -> `claude\.judgment`/);
  for (const model of [config.roles['claude.build'].model, config.roles['claude.judgment'].model]) assert.ok(!skill.includes(model), `SKILL.md names ${model}; use the role`);
  const pins = skill.split('### Model pins and dispatch')[1].split('\n### ')[0];
  assert.match(pins, /`claude\.build` builds, designs and writes text: pass `effort:"medium"` and no `fastMode`/);
  assert.match(pins, /`claude\.judgment` reviews Codex-built work.*`fastMode:false`/);
  const evals = JSON.parse(read('skills/golem-powers/agent-routing/evals/evals.json')).evals;
  const design = evals.find(e => e.name === 'design-task-claude-build');
  assert.match(design?.expected_output ?? '', /^claude\.build .*effort medium and no fastMode/);
  const review = evals.find(e => e.name === 'codex-built-pr-review-claude-judgment');
  assert.match(review?.expected_output ?? '', /^A fresh claude\.judgment reviews it/);
  for (const e of [design, review]) assert.ok(e.assertions.some(a => a.type === 'negative'), e.name);
});

test('large-plan generated phases and authored templates retain config-driven staffing', () => {
  const parent = join(root, 'docs.local/cx28'); mkdirSync(parent, { recursive: true });
  const dir = mkdtempSync(join(parent, 'scaffold-'));
  try {
    const run = spawnSync('bash', [join(root, 'skills/golem-powers/large-plan/scripts/scaffold-plan.sh'), dir, 'role-wiring', '2'], { encoding: 'utf8' });
    assert.equal(run.status, 0, run.stderr);
    for (const text of [readFileSync(join(dir, 'phase-1/README.md'), 'utf8'), readFileSync(join(dir, 'phase-2/README.md'), 'utf8'), read('skills/golem-powers/large-plan/workflows/scaffold.md'), read('skills/golem-powers/large-plan/workflows/collab.md')]) {
      assert.match(text, /`\/agent-routing`.*Routing rules \(SSOT\)/);
      assert.ok(text.includes('standards/model-roles.json'));
      assert.ok(text.includes('scripts/model-roles.mjs'));
    }
    const generated = readFileSync(join(dir, 'phase-1/README.md'), 'utf8');
    for (const text of [generated, readFileSync(join(dir, 'phase-2/README.md'), 'utf8'), read('skills/golem-powers/large-plan/workflows/scaffold.md')]) {
      assert.match(text, /## Invariant test\n- \*\*Invariant:\*\* \[behavior this slice must preserve\]\n- \*\*Test:\*\* \[command or case proving it before READY\]/);
    }
    const section = text => text.replaceAll('\\`', '`').split('## Choosing effort per phase')[1].split('## ')[0].trim();
    const phaseEffort = section(generated);
    assert.match(phaseEffort, /Effort is not in the model-roles config; the phase declares it\./);
    assert.match(phaseEffort, /48 verified runs/);
    assert.doesNotMatch(phaseEffort, /effort_note|config's effort/);
    for (const path of ['skills/golem-powers/large-plan/workflows/scaffold.md', 'skills/golem-powers/large-plan/scripts/scaffold-plan.sh']) {
      assert.equal(section(read(path)), phaseEffort, path);
    }

    const staffing = generated.split('## Tools')[1].split('## Choosing effort per phase')[0];
    const lines = staffing.split('\n').filter(line => /^- \*\*(Gatherer|Implementer|Reviewer|Lookup)/.test(line));
    assert.equal(lines.length, 4);
    for (const line of lines) {
      assert.match(line, /model: <resolved model>/);
      assert.match(line, /effort: <low\|medium\|high\|xhigh\|default>/);
      assert.match(line, /why: <one line>/);
    }
    assert.doesNotMatch(staffing, /effort: medium\b/);
    const implementer = generated.split('\n').find(line => line.startsWith('- **Implementer:**'));
    assert.match(implementer, /role selected via `\/agent-routing` § Routing rules \(SSOT\)/);
    assert.doesNotMatch(staffing, /Daybreak Blue implements|Claude reviews|Codex reviews/);
    for (const path of ['skills/golem-powers/large-plan/workflows/scaffold.md', 'skills/golem-powers/large-plan/scripts/scaffold-plan.sh']) {
      assert.equal(read(path).replaceAll('\\`', '`').split('\n').find(line => line.startsWith('- **Implementer:**')), implementer, path);
    }
  } finally { rmSync(dir, { recursive: true, force: true }); }
});

test('packaged helper role matches config and caller-selected brain-worker stays unpinned', () => {
  const helper = read('skills/golem-powers/orc/agents/orc-helper.md').split('---')[1];
  assert.match(helper, /role: claude.subagent.cheap/);
  assert.ok(helper.includes(`model: ${config.roles['claude.subagent.cheap'].alias}`));
  assert.match(helper, /^effort: medium$/m); // benched agent-level override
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


test('two-Macs placement keeps admission and vendor proof gates', () => {
  const text = read('skills/golem-powers/agent-routing/SKILL.md').split('## Dispatch Boundaries')[1].split('## Lead Topology')[0];
  for (const rule of [
    '**Two Macs (owner ruling 2026-12-11).**', 'Work is divided between them', 'Performance is measured on the M1',
    'never bypass their Mac\'s heavy admission', '`heavy-run` (golems `docs/heavy-run.md`) has 1 lane slot on the M1 and 2 on the M4, both M4 slots behind its pressure gate',
    '`scripts/hooks/heavy-suite.py` takes one of that tool\'s own slots, max 3 per Mac by default (`GOLEMS_HEAVY_SUITE_SLOTS`)',
    'The two are separate locks', 'quick focused unit tests run where you are',
    // orc ruling 2026-12-11 22:27: the M1 runs one heavy job at a time, stated as the rule though heavy-suite.py's lock does not enforce it yet.
    '**On the M1, heavy jobs run one at a time:**', 'That is the rule even though `heavy-suite.py`\'s own lock does not enforce it yet',
    '≥10 GiB disk guard', 'no-sync-window rule', 'PHX admission before any launch on the M1',
    'Deploys are the one exception: deploy hops (release, install, restart, live proof, seat reconnect) stay on the M4, and the M1 stays read-only for deploys',
  ]) assert.ok(text.includes(rule), rule);
  // Review r1 B1/B2: no single-job-per-Mac promise the tools do not keep, and PHX is not narrowed to leads.
  assert.doesNotMatch(text, /one at a time per Mac/);
  assert.doesNotMatch(text, /PHX admission before a lead's launch/);
  const hop = read('skills/golem-powers/agent-routing/SKILL.md').split('- **Deploy hops:**')[1].split('\n\n')[0];
  assert.match(hop, /Deploy hops stay on the M4 and the M1 stays read-only for deploys \(§ Dispatch Boundaries › Two Macs, the deploy exception\)/);
  assert.match(read('skills/golem-powers/orc/agents/deploy-local-prod.md'), /§ Dispatch Boundaries › Two Macs, the deploy exception/);
  const admission = read('skills/golem-powers/agent-routing/references/cross-machine.md').split('## 5. Admission')[1];
  for (const rule of ['never bypass their Mac\'s heavy admission', 'on the M1 they run one at a time', '1 lane slot on the M1 and 2 on the M4', 'max 3 per Mac by default', 'precedes any launch on the M1']) assert.ok(admission.includes(rule), rule);
  // The superseded placements stay as history only, never as live rules.
  assert.doesNotMatch(text, /^- M1 placement \(Etan, 2026-10-28\)/m);
  assert.doesNotMatch(text, /max 3 heavy lanes/);
  assert.doesNotMatch(text, /^- M1 \(T3\): a lead routes a worker to the M1/m);
  const rig = text.split('### M1 dispatch adapter')[1];
  assert.ok(rig, 'M1 dispatch adapter sub-heading is required');
  for (const rule of ['Codex workers only', 'recorded Claude-in-T3 proof passes', 'real `brain_search`, one skill invoked, no hook errors', 'same-turn BrainBar probe: the socket accepts and `brain_search` answers', 'failed probe is reported to the lead; the work stays on the M4', 'Leads never move']) assert.ok(rig.includes(rule), rule);
});

test('pool usage states the owner rule once and withdraws the ceiling and half rules', () => {
  const skill = read('skills/golem-powers/agent-routing/SKILL.md');
  const pools = skill.split('### Using the pools (owner ruling 2026-12-11)')[1]?.split('\n### ')[0];
  assert.ok(pools, 'pool usage section is required');
  for (const rule of ['Use every pool', 'Never empty a pool at the start of its week', 'Never launch a batch that will be cut off part way', 'one at a time', 'six uses', 'no daily percentage ceiling', 'under half',
    // Owner ruling 21 Dec 2026: the Antigravity Claude pool may be spent at any time around a reset; it is never left unused.
    'The Antigravity Claude pool (Claude models on provider `antigravity`) is the exception (owner ruling 21 Dec 2026): spend it at any time, before or after its reset; its only rule is that it is never left unused.',
    // Review r1 B4: sizing a batch is planning, never a brake on a running agent (fleet canon #5).
    'the dispatcher planning before it dispatches, not a usage brake: nothing pauses, slows or refuses an agent that is already running (fleet canon #5)',
    // Review r1 B3: the one exception agrees with § Antigravity's two-child design-help cap.
    'The one exception is the tokenlayer dashboard\'s design help, which keeps its existing cap of at most two Gemini children at once']) assert.ok(pools.includes(rule), rule);
  assert.doesNotMatch(pools, /limit is unchanged/);
  assert.match(read('skills/golem-powers/agent-routing/references/antigravity-uses.md'), /Design help only: at most two Gemini children/);
  assert.match(skill, /\| 3 \| Design help on the tokenlayer dashboard's UI \|.*at most two Gemini children/);
  assert.equal(skill.split('### Using the pools').length, 2, 'the rule is stated once');
  // Codex r1 on #1671 (B2), owner ruling 21 Dec 2026: rule 3 limits the Antigravity Gemini quota only, naming
  // its models; the Antigravity Claude pool follows normal Claude routing.
  for (const rule of ['**The Antigravity Gemini quota stays a few high-level jobs, one at a time**',
    'This rule limits only the Gemini models on provider `antigravity`: Gemini 4 Neon, Hydrogen, Flash and any other Gemini',
    'It does not limit the Antigravity Claude pool (owner ruling 21 Dec 2026): Claude models run through Antigravity follow normal Claude routing']) assert.ok(pools.includes(rule), rule);
  assert.doesNotMatch(skill, /pending an owner ruling/, 'the deferral is replaced by the ruling');
  assert.match(skill, /The Antigravity Gemini quota \(Gemini 4 Neon, plain or Orchestrator/);
  assert.doesNotMatch(skill, /Antigravity quota/, 'the two are named apart: Antigravity Gemini quota, Antigravity Claude pool');
  assert.equal(skill.split('Antigravity Claude pool').length, 3, 'the pool exception and rule 3, nowhere else');
});

test('public websites rounds start on weekends only (owner ruling 21 Dec 2026)', () => {
  const skill = read('skills/golem-powers/agent-routing/SKILL.md');
  const topology = skill.split('## Lead Topology')[1].split('## Goal Contract')[0];
  const line = topology.split('\n').filter(l => l.includes('Public websites run on weekends only'));
  assert.equal(line.length, 1, 'one line in § Lead Topology');
  assert.match(line[0], /owner ruling 21 Dec 2026/);
  assert.match(line[0], /Weekdays run sprints: the public websites lead \(and orc\) never starts a new website round on a weekday/);
  assert.equal(skill.split('weekends only').length, 2, 'the weekend rule is stated once');
  // Codex r1 on #1671 (B3), owner ruling 21 Dec 2026: the weekend days and their clock are named; weekday prep stays read-only.
  assert.match(line[0], /The weekend is Friday and Saturday, Israel time; Sunday to Thursday are weekdays\./);
  assert.match(line[0], /On a weekday, website work may still be prepared read-only \(read, plan and write it down; build nothing\)/);
});

test('routing SSOT opens with the work table and carries the defaults, risk-sized review and the Codex model list', () => {
  const skill = read('skills/golem-powers/agent-routing/SKILL.md');
  const ssot = skill.split('## Routing rules (SSOT)')[1].split('## Model roles')[0];
  assert.equal(ssot.match(/^### .+$/m)[0], '### Implementation and review', 'who builds and who reviews comes first');
  const block = ssot.split('### Implementation and review')[1].split('\n### ')[0];
  assert.ok(block.trim().startsWith('| Work | Implements | Reviews | Plus |'), 'the section opens with the table');
  assert.match(block, /\| Gathers, recons, audits \| Codex Terra at low or medium \|/);
  assert.match(block, /\| Pure file lookups \| a Haiku child/);
  // The 2026-10-18 flip trial and the 2026-10-28 mechanical-edit tier were replaced by the 2026-10-29 and 2026-12-14
  // rulings; the other-vendor rule has one way through, the per-PR allowance pr-loop describes.
  assert.doesNotMatch(skill, /EXPERIMENT, starting now|the tier for mechanical edits/);
  // Matched within one line, dots included: the old sentence names `codex.implement` before "with no exception".
  const noWayThrough = /always the other vendor[^\n]*with no exception/;
  const oldSentence = '- Reviewers (2026-10-29) are always the other vendor: Codex (`codex.implement`) reviews a Claude implementation, `claude.judgment` reviews a Codex implementation, with no exception.';
  assert.match(oldSentence, noWayThrough, 'the check recognises the sentence it bans');
  assert.doesNotMatch(skill, noWayThrough, 'the reviewer rule has one way through, the per-PR allowance');
  assert.match(block, /\.\.\/pr-loop\/references\/pr-creation\.md#same-vendor-allowance/);
  for (const rule of [
    'Default implementers (2026-10-29,', 'holistic/product work', '→ `claude.build` implements, at medium by default (owner ruling, 27 Dec 2026). Sonnet/Haiku never implement', 'Narrow technical work', 'Codex implements (Astra at medium by default; high with one line of why; § Codex seats D, 2026-12-14)', 'Reviewers (2026-10-29) are always the other vendor', 'No Neon, Gemini or other Antigravity model is the code reviewer, at any size', 'a Claude-built PR waits for an eligible reviewer', 'Never fast/priority', 'fresh context', 'bounded lifetime', 'explicit effort', 'serviceTier:"default"', 'Claude only', 'does not revert at a window reset',
  ]) assert.ok(block.includes(rule), rule);
  const sizing = ssot.split('### Review sizing')[1]?.split('\n### ')[0];
  assert.ok(sizing, 'review sizing section is required');
  for (const rule of [
    '"XS/S: 1 reviewer, 1 round." (Etan 2026-10-18, via orc collab)',
    'Bugbot stays retired.',
    'M: up to 2 rounds',
    'No Neon, Gemini or other Antigravity model is the code reviewer, at any size',
    '"a Codex worker uses computer use to record the changed states (default, hover, clicked, …), then hands the recording to an Opus reviewer."',
    '"That reviewer loads the frontend-design skill (`frontend-design:frontend-design`, the latest Anthropic one) and judges the UX/UI."',
  ]) assert.ok(sizing.includes(rule), rule);
  const pins = ssot.split('### Model pins and dispatch')[1];
  for (const rule of [
    'gpt-6.3-astra is the default, with gpt-6-luna and gpt-6.1-terra', 'Sol (gpt-6.2-sol, gpt-6.1-sol) is selectable only by an explicit per-task choice', '"**Never gpt-5.6-\\*** (luna, sol, terra)"', '"gpt-6-astra only when Etan asks for it."',
    'The older Astras (gpt-6-astra, gpt-6.2-astra) still need Etan\'s own explicit ask',
    'configured candidate gates', 'RT-2', 'refused',
  ]) assert.ok(pins.includes(rule), rule);
  // The frontend flow adds taste review while preserving cross-vendor review.
  const uiLine = sizing.split('\n').find(l => l.startsWith('- UI flow (Etan FRONTEND RULE'));
  assert.ok(uiLine, 'frontend UI flow line is required');
  for (const rule of ['2026-10-28', 'red-team Claude', 'BOTH skills', "the table's Codex reviewer (cross-vendor, canon #1)", 'Codex plumbing', 'already the other vendor', 'Both reviews cite the Visual proof']) assert.ok(uiLine.includes(rule), rule);
  for (const rule of ['never the implementer', 'frontend-design:frontend-design', 'emil-design-eng', 'round caps', 'full panel']) assert.ok(sizing.includes(rule), rule);
  const matrix = skill.split('## Role Matrix')[1].split('### Evidence')[0];
  // Decision rules 1, 3 and 5 name the standing routes as the only rule (the temporary window ended 4 Dec 2026).
  assert.match(matrix, /3\. Code or file changes follow the Routing rules \(SSOT\) table:.*Codex Astra at medium by default \(§ Codex seats D\)/);
  assert.match(matrix, /1\. Read-only query, scan, search, recon or audit -> § Gathering \(2026-11-27 21:09\): Codex Terra at low or medium/);
  assert.match(matrix, /5\. Mixed gather \+ implement work -> select the gatherer from § Gathering and the implementer from the standing work table\./);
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

test('large-plan staffing lines resolve through the SSOT including any dated trial and the Codex model list', () => {
  for (const path of ['skills/golem-powers/large-plan/workflows/scaffold.md', 'skills/golem-powers/large-plan/scripts/scaffold-plan.sh']) {
    const lines = read(path).replaceAll('\\`', '`').split('\n');
    assert.match(lines.find(l => l.startsWith('- **Implementer:**')), /Routing rules \(SSOT\), including any dated trial>/, path);
    assert.match(lines.find(l => l.startsWith('- **Reviewer / decisions:**')), /including any dated trial and review sizing>/, path);
    assert.match(lines.find(l => l.startsWith('- **Config:**')), /Codex dispatches use only the allowed Codex models in `\/agent-routing` § Model pins and dispatch\./, path);
  }
});

test('lead topology records model and tier-change reason', () => {
  const text = read('skills/golem-powers/agent-routing/SKILL.md').split('## Lead Topology')[1].split('## Goal Contract')[0];
  assert.ok(text.includes("6. A lead's model is written in its lane brief, signature line and claim post; a mid-sprint tier change names its reason (budget | quality | stall)."));
});

test('one PR = one fresh implementer replaces lane-wide worker reuse', () => {
  const skill = read('skills/golem-powers/agent-routing/SKILL.md');
  const topology = skill.split('## Lead Topology')[1].split('## Goal Contract')[0];
  const goal = skill.split('## Goal Contract')[1].split('## Cross-Skill Ownership')[0];
  for (const rule of [
    '**One PR = one fresh implementer.**',
    'Dependent stacks are no exception',
    'a Codex child ends at one PR, or about 2 h or 40 turns; a Codex-led seat at about 100 turns or 6 h (§ Codex seats)',
    'Never re-inject full plans or logs.',
    '"reviewers fresh per implementer (same PR may reuse them)"',
    'at most four Codex builders at once per lead',
    '"it re-uses workers instead of settling and opening new ones, like that ship 2246 chat that had 25 prs, 24 merged"',
    '(Etan 2026-10-18, via orc collab)',
    'settle',
  ]) assert.ok(topology.includes(rule), rule);
  assert.doesNotMatch(topology, /follow-ups on its own diff/);
  assert.doesNotMatch(goal, /continue the same lane/);
  assert.match(goal, /a new PR gets a fresh implementer/);
  assert.ok(skill.includes('fleet canon #5 owns the numbers'));
  assert.ok(!skill.includes('2–3 concurrent Claude dispatches'));
  const ops = read('skills/golem-powers/agent-routing/references/delegation-operations.md');
  assert.doesNotMatch(ops, /Reuse before spawn|do not fork the lane/);
  assert.match(ops, /\*\*One PR = one fresh implementer\.\*\*/);
  const incidents = read('skills/golem-powers/agent-routing/references/verification-and-incidents.md');
  assert.doesNotMatch(incidents, /Reuse managed workers/);
  assert.doesNotMatch(incidents, /existing managed worker, reuse that `agent_id`/);
  assert.doesNotMatch(incidents, /supersede the same worker with the full mission/);
  assert.match(incidents, /supersede only within the same PR/);
  assert.match(incidents, /additional PR gets a fresh implementer with a compact checkpoint/);
  const suite = JSON.parse(read('skills/golem-powers/agent-routing/evals/evals.json'));
  for (const name of ['fresh-implementer-next-pr-idle-worker', 'same-pr-review-fix-reuses-implementer', 'codex-turn-cap-fresh-delegate', 'codex-concurrency-cap-queue-fifth']) {
    const e = suite.evals.find(e => e.name === name);
    assert.ok(e?.prompt && e.expected_output, name);
    assert.ok(e.assertions.some(a => a.type === 'negative'), name);
  }
  assert.doesNotMatch(JSON.stringify(suite.evals.find(e => e.id === 15)), /Reuses the existing `brainlayerCodex` worker unless/);
});

test('short plans use the same skeleton and multi-PR plans declare invariant tests and chain span', () => {
  const text = read('skills/golem-powers/large-plan/SKILL.md');
  for (const rule of ['ALWAYS use `/large-plan` for planning', 'a few lines', 'same skeleton', 'Each slice of a multi-PR plan declares its invariant test', 'chain span as its convergence metric']) assert.ok(text.includes(rule), rule);
  assert.match(read('skills/golem-powers/large-plan/workflows/scaffold.md'), /## Invariant test/);
  // /agent-routing links the effort rungs by this section name; the skill points on to the template.
  assert.match(text, /### Choosing effort per phase\n[^]*scaffold\.md#5-fill-in-phase-readmes/);
});

test('large-plan defaults to T3-native execution and keeps cmux monitors as an adapter', () => {
  const dir = 'skills/golem-powers/large-plan';
  const skill = read(`${dir}/SKILL.md`);
  const t3 = skill.split('### T3-native execution (default in T3)')[1]?.split('\n### cmux adapter: parallel rounds')[0];
  assert.ok(t3, 'T3-native execution section precedes the cmux adapter');
  for (const rule of [
    'agent-routing/references/t3-native.md', '`delegate_task`', '`taskId`', 'completion notification is the liveness guard',
    'one name waiter also watches it', 'no second collab monitor', `Don't relay worker updates into chat`, 'then end your task.', 'for awareness only', 'never from a waiter-woken turn', '`ScheduleWakeup`', '`CronCreate`', 'end the turn', 'verify the artifact',
    '`watch_pull_request`', '`codex.subagent.mechanical`', 'deadline', 'one terminal report',
    'No routine list or rearm', 'child for PR waiting', 'outside T3 only',
    '`task_cancel`', '`unwatch_pull_request`',
  ]) assert.ok(t3.includes(rule), rule);
  assert.ok(skill.split('### cmux adapter: parallel rounds')[1].split('\n## ')[0].includes('(adapters/cmux.md)'), 'the skill points at the cmux adapter file');
  assert.doesNotMatch(skill, /Arm(s)? the addressed monitor/, 'the monitor procedure lives only in the cmux adapter');
  const cmux = read(`${dir}/adapters/cmux.md`);
  assert.ok(cmux.includes('Arm the addressed monitor **before dispatching any worker**'), 'round monitor procedure lives in the cmux adapter');
  assert.match(cmux, /\| Feature \| cmux adapter: Claude Code \| cmux adapter: universal fallback \|/);
  for (const path of [`${dir}/SKILL.md`, `${dir}/adapters/codex.md`, `${dir}/adapters/claude.md`, `${dir}/adapters/cmux.md`, `${dir}/adapters/capabilities.yaml`, `${dir}/workflows/collab.md`]) {
    const text = read(path);
    assert.doesNotMatch(text, /Codex uses packaged|Codex seats use (its|the) packaged|collab-monitor\.sh (start|follow)/, `${path}: Codex seats run no collab monitor`);
  }
  assert.ok(read(`${dir}/adapters/codex.md`).includes('Codex seats must not poll collabs; T3 delegate completions already wake you.'));
  const arm = read(`${dir}/workflows/collab.md`).split('### 4. Arm addressed watches')[1].split('### 5.')[0];
  assert.ok(arm.includes('**T3 (default in T3):**') && arm.includes('**cmux adapter:**'), 'collab step 4 branches T3 vs cmux');
  const suite = JSON.parse(read(`${dir}/evals/evals.json`));
  assert.equal(new Set(suite.evals.map(e => e.id)).size, suite.evals.length);
  for (const [id, name] of [[30, 't3-next-batch-delegate-no-guards'], [31, 't3-ci-watch-parent-native-only'], [32, 'codex-lead-refuses-collab-monitor'], [33, 'cmux-fleet-keeps-monitor-adapter']]) {
    const e = suite.evals.find(e => e.id === id);
    assert.equal(e?.name, name);
    assert.ok(e.prompt && e.expected_output && e.assertions.length >= 2, name);
  }
  // Review round 1: generated collab/kickoff instructions carry no polling cadence; cmux cadence is labelled.
  const collab = read(`${dir}/workflows/collab.md`);
  const scaffoldDoc = read(`${dir}/workflows/scaffold.md`);
  const header = collab.split('## Collab File Structure (MANDATORY)')[1].split('## References')[0];
  assert.ok(header.includes('completion notification') && header.includes('`watch_pull_request`'), 'collab header template wakes on notifications');
  const kickoff = scaffoldDoc.split('### Kickoff Prompt:')[1].split('Start now.')[0];
  assert.ok(kickoff.includes('completion notification') && kickoff.includes('`watch_pull_request`'), 'kickoff prompt wakes on notifications');
  const pollParent = join(root, 'docs.local/cx28'); mkdirSync(pollParent, { recursive: true });
  const scaffoldDir = mkdtempSync(join(pollParent, 'poll-'));
  try {
    assert.equal(spawnSync('bash', [join(root, `${dir}/scripts/scaffold-plan.sh`), scaffoldDir, 'poll-check', '2'], { encoding: 'utf8' }).status, 0);
    const generated = [readFileSync(join(scaffoldDir, 'phase-1/README.md'), 'utf8'), readFileSync(join(scaffoldDir, 'phase-2/README.md'), 'utf8')];
    const polling = /every (\[?N\]?|\d+) min|poll (reviews|the collab|collab)|read (this|the) (collab )?file every|\/loop \d|CronCreate\(|ScheduleWakeup\(/i;
    for (const [where, text] of [['collab header', header], ['kickoff prompt', kickoff], ['scaffold header rule', scaffoldDoc.split('**Mandatory sections to fill at scaffold time')[1].split('**Additional sections')[0]], ...generated.map((t, i) => [`generated phase-${i + 1}`, t])]) {
      assert.doesNotMatch(text, polling, `${where}: no polling cadence in generated instructions`);
    }
    for (const path of [`${dir}/SKILL.md`, `${dir}/workflows/collab.md`, `${dir}/workflows/scaffold.md`, `${dir}/workflows/execute-phase.md`, `${dir}/adapters/claude.md`, `${dir}/adapters/cmux.md`, `${dir}/adapters/codex.md`]) {
      for (const para of read(path).split(/\n\s*\n/).filter(p => polling.test(p) || /30\+ min|30-minute expiry|keep polling/i.test(p))) {
        assert.match(para, /cmux adapter|never|Does not|Do not poll|No polling|must not poll/i, `${path}: cadence must be labelled cmux adapter: ${para}`);
      }
    }
  } finally { rmSync(scaffoldDir, { recursive: true, force: true }); }
  // Old evals 4-5 distinguish T3 completion notifications from the cmux adapter; none reward /loop or CronCreate.
  for (const id of [4, 5]) {
    const e = suite.evals.find(e => e.id === id);
    assert.ok(e.expected_output.includes('completion notification') && e.expected_output.includes('cmux adapter'), `eval ${id} expected_output branches T3 vs cmux adapter`);
    assert.doesNotMatch(e.expected_output, /\/loop|CronCreate/, `eval ${id} expected_output does not reward /loop or CronCreate`);
    for (const a of e.assertions) {
      if (/\/loop|CronCreate|ScheduleWakeup/.test(a.description)) assert.match(a.name, /-negative$/, `eval ${id} ${a.name}: polling only as a negative`);
    }
    assert.ok(e.assertions.some(a => a.description.includes('completion notification')), `eval ${id} asserts the T3 completion notification`);
    assert.ok(e.assertions.some(a => a.description.includes('cmux adapter')), `eval ${id} asserts the cmux adapter branch`);
  }
  // Watcher recipe resolves through the PR10 contract, not a self-declared authorisation.
  for (const path of [`${dir}/SKILL.md`, `${dir}/adapters/codex.md`]) {
    assert.ok(read(path).includes('node scripts/model-roles.mjs codex.subagent.mechanical --use watcher'), `${path}: watcher role resolves via --use watcher`);
  }
  assert.doesNotMatch(skill, /this ruling is the authorisation for the watch use/);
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


test('large-plan install scope includes short work', () => {
  const text = read('skills/golem-powers/large-plan/INSTALL_PROMPT.md');
  assert.match(text, /ALWAYS use.*planning/);
  assert.match(text, /short work.*few lines.*same skeleton/);
  assert.doesNotMatch(text, /NOT for: single-file changes/);
});

test('agent-routing has a first-class T3-native child lifecycle and keeps cmux as an adapter', () => {
  const skill = read('skills/golem-powers/agent-routing/SKILL.md');
  const fanOut = skill.split('## Fan-out engine')[1].split('\n## ')[0];
  assert.match(fanOut, /\| .*T3 `delegate_task`.*\|/);
  assert.doesNotMatch(fanOut, /\| Visible, multi-vendor, long-running, human-watchable workers \| cmux fleet/);
  const t3 = skill.split('## T3-native dispatch')[1]?.split('\n## ')[0];
  assert.ok(t3, 'T3-native dispatch section is required');
  assert.ok(t3.trim().split('\n').length <= 20, 'T3-native dispatch section stays <=20 lines');
  assert.match(t3, /references\/t3-native\.md/);
  assert.match(skill.split('## Read Map')[1].split('\n## ')[0], /references\/t3-native\.md/);
  const boundaries = skill.split('## Dispatch Boundaries')[1].split('## Lead Topology')[0];
  const cmux = boundaries.split('### cmux adapter')[1];
  assert.ok(cmux, 'cmux adapter sub-heading is required');
  for (const kept of ['cmux fleet (`/cmux-agents`)', 'Visible-worker launch law lives in fleet canon #6', 'Codex workers edit only their delegated worktree; their Claude lead owns acceptance']) assert.ok(cmux.includes(kept), kept);
  const owners = skill.split('## Cross-Skill Ownership')[1];
  assert.match(owners, /`\/collab-monitor`: cmux\/collab-mail only.*T3 children.*completion notifications/);

  const ref = read('skills/golem-powers/agent-routing/references/t3-native.md');
  for (const rule of [
    '`orchestrator_capabilities`', 'never a native tool\'s model list', 'canon #5',
    '`delegate_task`', '`taskId`', '`clientRequestId`', '`isolation: "worktree"`', 'committed', 'gitignored', 'absolute paths',
    'end the turn', 'verify the artifact',
    'NEW `delegate_task`', 'prior findings', '`childThreadId`', '`t3_thread_send`',
    '`hasPendingQuestion`', '"workers never ask Etan routing questions"', '(Etan 2026-10-18, via orc collab)',
    '`t3_thread_launch`', '`create_threads`', '`link_pull_request`', '`watch_pull_request`', 'parent-owned',
    'Lead Topology #5',
  ]) assert.ok(ref.includes(rule), rule);
  assert.doesNotMatch(ref, /at most (4|four) Codex|No Codex session lives past one PR|about 2 h or 40 turns|100 turns/, 'point to Lead Topology, do not restate it');

  // Review r1 MAJOR: task completion (status/workState/summary) is separate from later child-thread runs.
  assert.doesNotMatch(ref, /`hasPendingChildRuns` means the child is not finished/);
  const onWake = ref.split('## 4.')[1].split('\n## ')[0];
  for (const rule of ['`workState`', '`result_available`', '`waiting_for_children`', '`summary`', 'stable', '`hasPendingChildRuns`', 'does not reopen', '`task_cancel`']) assert.ok(onWake.includes(rule), rule);
  assert.match(onWake, /`hasPendingChildRuns`[^\n]*(?:\n[^\n]+)*not a reason to (?:delay|wait)/);

  // Review r1 BLOCKING: delegation-operations monitor loop + no-worktree are the cmux adapter; T3 readers go to t3-native.md.
  const readMap = skill.split('## Read Map')[1].split('\n## ')[0];
  const opsLine = readMap.split('\n').find(l => l.includes('references/delegation-operations.md'));
  assert.match(opsLine, /cmux/);
  const t3Line = readMap.split('\n').find(l => l.includes('references/t3-native.md'));
  assert.match(t3Line, /owns the T3 (?:child )?lifecycle/);
  assert.match(t3Line, /not delegation-operations\.md|instead of .*delegation-operations\.md/);
  const ops = read('skills/golem-powers/agent-routing/references/delegation-operations.md');
  assert.match(ops, /\*\*Adapter scope\.\*\*[^\n]*cmux[^\n]*references\/t3-native\.md|\*\*Adapter scope\.\*\*[\s\S]{0,400}t3-native\.md/);
  const monitorLine = ops.split('\n').find(l => l.includes('own monitor loop'));
  assert.match(monitorLine, /cmux/);
  const seqRow = ops.split('\n').find(l => l.startsWith('| Sequential specialist'));
  assert.match(seqRow, /cmux/);
  assert.match(ops, /\| T3 child[^\n]*`isolation: "worktree"`/);

  const suite = JSON.parse(read('skills/golem-powers/agent-routing/evals/evals.json'));
  assert.equal(new Set(suite.evals.map(e => e.id)).size, suite.evals.length);
  for (const [id, name] of [[80, 't3-review-round-new-delegate-task'], [81, 't3-dispatch-worker-lifecycle'], [82, 't3-child-done-verify-before-relay'], [83, 't3-new-thread-vs-subagent'], [84, 't3-completed-with-pending-child-runs']]) {
    const e = suite.evals.find(e => e.id === id);
    assert.equal(e?.name, name);
    assert.ok(e.prompt && e.expected_output, name);
    assert.ok(e.assertions.some(a => a.type === 'negative'), name);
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

test('Codex-led seats carry the 28 Dec 2026 ruling and no lifted rule stays beside it', () => {
  const dir = 'skills/golem-powers/agent-routing';
  const skill = read(`${dir}/SKILL.md`);
  const seats = skill.split('### Codex seats (2026-11-13)')[1]?.split('\n## ')[0];
  assert.ok(seats, '§ Codex seats is required');
  for (const rule of [
    '**Codex-led seats and recon (owner ruling, 28 Dec 2026, relayed by orc).**', 'Only orc names a mission', 'The lead starts it and each successor as its own delegate child, answers its mail, wakes it when its builders finish and takes its reports; orc gets only blockers the lead cannot decide.',
    'A Codex seat never starts a reviewer, never merges and never changes a guard.', 'the merge, installs and releases',
    'about 100 turns or 6 hours', 'about 2 hours or 40 turns', 'four Codex builders at once, up to eight Codex children while the others only read',
    'never fast; xhigh only on orc\'s word; nobody waits inside a turn', 'Sun 3 Jan 2027',
  ]) assert.ok(seats.includes(rule), rule);
  const all = [skill, ...['model-and-effort', 't3-native', 'delegation-operations'].map(name => read(`${dir}/references/${name}.md`))].join('\n');
  assert.doesNotMatch(all, /No Codex lead seats|Codex has no lead seats|Codex never holds a lead seat|Codex threads are workers only|at most 4 Codex workers|No Codex session lives past one PR|never a Codex child|\| not Codex \|/);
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

// The checks above only prove that the right words are there. A sentence added beside them can still take the rule
// back, so refuse a ban on what the mission bullets and rule C allow, and a permission for what they ban.
const SEAT_CONTRADICTIONS = [
  /\b(?:never|not|no|nor|cannot|can't|doesn't|don't|mustn't)\b[^.;]*\b(?:orchestrat|coordinat|gather|recon|audit|leads? (?:(?:a|an|any|the|bounded|named) )*missions?\b)/i,
  /\b(?:orchestrat\w*|coordinat\w*|gather\w*|recons?|audits?)\b[^.;]*\b(?:never|not|no longer|cannot|off Codex)\b/i,
  /\bonly runs? scripts\b(?:(?!\b(?:not|never|cannot)\b)[^.;])*\b(?:may|can|goes?)\b[^.;]*\bCodex\b/i,
  /\b(?:may|can)\b(?:(?!\b(?:not|never|nor)\b)[^.;])*\bleads? (?:a|an|any|the) repos?\b/i,
];
const seatContradiction = line => SEAT_CONTRADICTIONS.map(re => re.exec(line)?.[0]).find(Boolean);

test('Codex-led seats: nothing beside the mission bullets or rule C contradicts them', () => {
  const lines = read('skills/golem-powers/agent-routing/SKILL.md').split('\n');
  const [repo, mission, ruleC] = ['- **Repo leads are Claude only**', '- **What a Codex seat may lead:**', '- **C.** ']
    .map(start => {
      const line = lines.find(l => l.startsWith(start));
      assert.ok(line, start);
      assert.equal(seatContradiction(line), undefined, start);
      return line;
    });
  // Anywhere else, a sentence about a Codex seat may not take the mission away either.
  for (const sentence of lines.flatMap(l => l.split(/(?<=[.;])\s/)).filter(s => /\bCodex(?:-led)? seats?\b/.test(s)))
    assert.equal(seatContradiction(sentence), undefined, sentence);
  // The check must be able to fail: each line, with a contradiction added, is refused.
  for (const [line, added] of [
    [repo, 'It never orchestrates.'], [repo, 'A Codex seat does not gather.'], [mission, 'Orchestration is not for Codex.'],
    [mission, 'A Codex seat may not lead a mission.'], [ruleC, 'Codex never gathers.'], [ruleC, 'Recons stay off Codex.'],
    [ruleC, 'A job that only runs scripts may go to Codex.'], [repo, 'A Codex seat may lead a repo.'],
  ]) assert.ok(seatContradiction(`${line} ${added}`), added);
  // And it must let the rule itself through, in other words.
  for (const sound of ['A Codex seat must never lead a repo.', 'It may not lead the repo.', 'A Codex seat may lead a mission orc names.'])
    assert.equal(seatContradiction(`${repo} ${sound}`), undefined, sound);
});

test('the Claude Opus worker override is dated, scoped and points back from every Claude-cap mention', () => {
  const text = read('skills/golem-powers/agent-routing/SKILL.md');
  const markers = [...text.matchAll(new RegExp(OVERRIDE_RE.source, 'g'))];
  assert.equal(markers.length, 1, 'one dated override marker');
  assert.deepEqual(markers[0].slice(1), ['2026-12-23T21:35:00+02:00', '2027-01-04T02:00:00+02:00']);
  const topology = text.split('## Lead Topology')[1].split('\n## ')[0];
  const line = topology.split('\n').find(l => l.includes('<!-- dated-override'));
  assert.ok(line?.includes('**Claude Opus workers, dated override (owner ruling, 23 Dec 2026).**'), 'the override sits in § Lead Topology #5');
  for (const part of ['*Authority:* the owner.', "*Affects:* fleet canon #5's Claude worker caps.", '*Scope:* every Claude lead.',
    '*Start:* Wed 23 Dec 2026 21:35 Jerusalem time.', '*Expiry:* Mon 4 Jan 2027 02:00 Jerusalem time.',
    'no limit of two or four Claude Opus workers and no shared ceiling of seven', 'as many Opus workers as its queue can use properly and its Mac can carry',
    'the heavy-job rules on each Mac', 'one fresh builder per PR', 'the other-vendor reviewer', 'never fast or priority', 'the Codex concurrency cap (above)',
    '*Reverts to:* at the expiry the numbers in fleet canon #5 apply again by themselves']) assert.ok(line.includes(part), part);
  const pins = text.split('### Model pins and dispatch')[1].split('\n### ')[0];
  assert.match(pins, /fleet canon #5 owns the numbers\. Until Mon 4 Jan 2027 02:00 Jerusalem time a dated override lifts its Claude Opus worker caps \(§ Lead Topology #5\)/);
  assert.match(topology, /Until Mon 4 Jan 2027 02:00 Jerusalem time that cap is lifted by the dated override in #5/);
});
