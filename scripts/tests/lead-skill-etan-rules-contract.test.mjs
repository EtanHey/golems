import { expect, test } from "bun:test";
import { readdirSync, readFileSync, statSync } from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";
import { resolveModelRole } from "../model-roles.mjs";

// CONTRACT-PRESENCE TEST, not an agent-behavior measurement. It checks the
// skill TEXT for Etan's three 2026-10-19 rulings (via orc): the required
// instruction is present where a lead reads it, the contrary instruction is
// absent from every lead-skill file, and each behavior eval carries real
// assertions. Live behavior evals (with/without skill) are run by the lead
// after merge. The mutant tests at the bottom prove each check fails when the
// text is reversed, so a check that passes on any text cannot hide here.
// The executable root fast-forward proof is pr-loop-root-ff.test.mjs.
//
// LIMIT (lead ruling, #811 r2; same as #803/#804): this is a presence/absence
// lint. Sentence-level negation can fool it (a reversed rule phrased with an
// unrelated "not" or "never" passes), and an eval assertion is checked for
// presence, not correctness. Do not harden the negation heuristics further:
// semantic correctness is gated by the lead's live behavior evals after merge.
const here = path.dirname(fileURLToPath(import.meta.url));
const root = path.join(here, "..", "..");
const skillsDir = path.join(root, "skills", "golem-powers");
const SKILLS = ["pr-loop", "large-plan", "agent-routing"];

function walk(dir) {
  return readdirSync(dir).flatMap((name) => {
    const full = path.join(dir, name);
    if (statSync(full).isDirectory()) return name === "results" ? [] : walk(full);
    return full.endsWith(".md") ? [full] : [];
  });
}
function loadCorpus() {
  const docs = {};
  for (const skill of SKILLS) {
    for (const file of walk(path.join(skillsDir, skill))) docs[path.relative(skillsDir, file)] = readFileSync(file, "utf8");
  }
  const evals = {};
  for (const skill of SKILLS) {
    evals[skill] = JSON.parse(readFileSync(path.join(skillsDir, skill, "evals", "evals.json"), "utf8")).evals;
  }
  return { docs, evals };
}

test("thread-group evals cover open workers, ungrouping, and local evidence", () => {
  const { docs, evals } = loadCorpus();
  const localGrouping = /other Mac.+gate passes only an exact entry.+cannot read that Mac's threads.+any other group stays refused/i;
  const groups = flat(section(docs["agent-routing/references/t3-native.md"], "### Thread groups"));
  expect(groups.replaceAll("`", "")).toMatch(localGrouping);
  const groupCases = new Map(evals["agent-routing"].filter(c => c.category === "t3-thread-groups")
    .map(c => [c.id, c]));
  for (const [id, expectation] of [
    [118, localGrouping],
    [119, /group the lead first.+queued worker in the same group.+any state/i],
    [120, /running top-level worker.+BrainLayer group.+repo it works on, not its lead's.+owner-created lead stays ungrouped.+VoiceLayer group/i],
    [121, /delegate child stays ungrouped/i],
    [122, /ungroup.+lead.+same turn.+last worker settles/i],
  ]) {
    const scenario = groupCases.get(id);
    expect(scenario?.expected_output).toMatch(expectation);
    expect(scenario.assertions.some(a => a.type === "behavioral")).toBe(true);
    expect(scenario.assertions.some(a => a.type === "negative")).toBe(true);
  }
  expect(groupCases.get(123)?.expected_output).toMatch(/leave coach pinned and ungrouped/i);
});
const flat = (text) => text.replace(/\s+/g, " ");
// Raw-text section: from a heading line to the next heading of the same or higher level.
function section(text, heading) {
  const at = text.indexOf(`${heading}\n`);
  if (at < 0) return "";
  const level = heading.match(/^#+/)[0].length;
  const rest = text.slice(at + heading.length + 1);
  const next = rest.search(new RegExp(`^#{1,${level}} `, "m"));
  return next < 0 ? rest : rest.slice(0, next);
}
// Clauses: sentence ends, semicolons and table cells bound an instruction.
const clauses = (text) => flat(text).split(/(?<=[.!?;])\s+|\s\|\s/).filter(Boolean);
const NEGATION = /\b(?:never|without|not|no|nothing|only|except|instead)\b|n't\b|\bWRONG\b/i;

const RULE_1 =
  "Nothing waits on Etan except true one-way doors: deleting data/creds/accounts, money, messaging people. Tags, releases, installs, deploys, upgrades ship without asking.";
const RULE_2 =
  "Leads never do ops themselves: deploy hops go to the `deploy-local-prod` sub-agent; mechanical checks and waits go to Haiku or gpt-6-luna.";
const RULE_3 = "Leads keep the root checkout ff-only current after each merge.";
const SOURCE = "(Etan 2026-10-19, via orc";

function rule1({ docs }) {
  const errors = [];
  const gates = flat(section(docs["pr-loop/SKILL.md"], "## Hard Gates"));
  if (!gates.includes(RULE_1) || !gates.includes(SOURCE)) errors.push("pr-loop Hard Gates lacks the canonical rule-1 quote");
  if (!/human-confirm-gate[^.]*\bone-way door/.test(gates)) errors.push("Hard Gates must keep the human-confirm-gate token as a one-way door");
  for (const rel of ["pr-loop/references/pr-creation.md", "large-plan/workflows/collab.md",
    "agent-routing/references/delegation-operations.md", "agent-routing/SKILL.md"]) {
    if (!flat(docs[rel]).includes("2026-10-19, via orc")) errors.push(`${rel}: rule-1 pointer missing`);
  }
  // Contrary instruction: asking or waiting for Etan before a ship step.
  const ask = /\b(?:ask\w*|approv\w*|confirm\w*|wait\w*|stop\w*|permission|sign-off|go-ahead|blocked on)\b/i;
  const ship = /\b(?:tag|tags|tagging|release\w*|install\w*|deploy\w*|upgrade\w*)\b/i;
  for (const [rel, text] of Object.entries(docs)) {
    for (const raw of clauses(text)) {
      const c = raw.replace(/\(Etan \d{4}-\d\d-\d\d[^)]*\)/g, ""); // a dated citation is not an ask
      if (/\bEtan\b/.test(c) && ask.test(c) && ship.test(c) && !NEGATION.test(c)) errors.push(`${rel}: asks Etan before shipping: ${c}`);
    }
  }
  return errors;
}

function rule2({ docs }) {
  const errors = [];
  const routing = docs["agent-routing/SKILL.md"];
  if (!flat(routing).includes(RULE_2)) errors.push("agent-routing lacks the verbatim rule-2 quote");
  const cheap = flat(section(routing, "## Cheap sub-agents"));
  if (!cheap.includes('subagent_type: "deploy-local-prod"')) errors.push("Cheap sub-agents must dispatch deploy-local-prod");
  if (!cheap.includes("node scripts/model-roles.mjs claude.subagent.mechanical --field alias")) errors.push("checks/waits must resolve claude.subagent.mechanical");
  if (!cheap.includes("node scripts/model-roles.mjs codex.subagent.mechanical --use watcher")) errors.push("checks/waits must name the Codex watcher route");
  const gate = flat(section(docs["pr-loop/references/merge-and-verification.md"], "## Feature-Batch Gate"));
  if (!gate.includes("`deploy-local-prod` sub-agent and verifies the artifact it reports; it does not run the hop itself")) errors.push("batch gate must route the deploy hop");
  for (const rel of ["pr-loop/SKILL.md", "large-plan/SKILL.md"]) {
    const body = flat(docs[rel]);
    if (!body.includes("Leads never do ops themselves** (Etan 2026-10-19, via orc)") || !body.includes("`/agent-routing` § Lead Topology #7")) errors.push(`${rel}: rule-2 pointer missing`);
  }
  // Contrary instruction: the lead runs ops, or checks/waits are handed to the lead or the cheap tier.
  for (const [rel, text] of Object.entries(docs)) {
    for (const c of clauses(text)) {
      if (NEGATION.test(c)) continue;
      if (/\b(?:the )?leads?\b[^.]*\b(?:runs?|running|does|performs?|executes?|handles?)\b[^.]*\b(?:deploy\w*|install\w*|hop|probe|restart|reconnect|wait\w*|checks?)\b/i.test(c)) errors.push(`${rel}: lead runs ops: ${c}`);
      if (/\b(?:checks?|waits?)\b[^.]*\b(?:go|goes|routed?|belong)\b[^.]*\bto (?:the lead|`?claude\.subagent\.cheap`?)/i.test(c)) errors.push(`${rel}: checks/waits misrouted: ${c}`);
    }
  }
  return errors;
}

function rule3({ docs }) {
  const errors = [];
  const tracking = section(docs["pr-loop/references/merge-and-verification.md"], "### After Merge: Update Tracking (MANDATORY)");
  if (!flat(tracking).includes(RULE_3)) errors.push("Update Tracking lacks the rule-3 quote");
  const block = tracking.match(/```bash\n([\s\S]*?)```/)?.[1] ?? "";
  if (!/set -eu/.test(block)) errors.push("root block must set -eu");
  if (!/if \[ "\$BRANCH" != "\$DEFAULT" \]; then[\s\S]*?exit [1-9]/.test(block)) errors.push("root block must exit when off the default branch");
  if (!/fetch[^\n]*\|\| \{[^}]*exit [1-9]/.test(block)) errors.push("root block must stop on a failed fetch");
  if (!/merge -q --ff-only[^\n]*\|\|\s*\{[^}]*exit [1-9]/.test(block)) errors.push("root block must stop on a failed ff-only merge");
  if (/\breset\b|--force|\bstash\b|\brebase\b/.test(block)) errors.push("root block must never force");
  if (!/Re-read those files/.test(flat(tracking))) errors.push("Update Tracking must re-read changed instructions");
  // One canonical block: no unguarded copy anywhere else in the lead skills.
  for (const [rel, text] of Object.entries(docs)) {
    const copies = text.match(/merge (?:-q )?--ff-only (?:"?origin)/g)?.length ?? 0;
    const allowed = rel === "pr-loop/references/merge-and-verification.md" ? 1 : 0;
    if (copies > allowed) errors.push(`${rel}: unguarded ff-only copy`);
  }
  const plan = flat(docs["large-plan/SKILL.md"]);
  if (!plan.includes(RULE_3) || !plan.includes("§ After Merge: Update Tracking, step 1")) errors.push("large-plan must point at the guarded block");
  return errors;
}

const EVALS = {
  "pr-loop": { "release-install-ships-while-etan-away": /human-confirm-gate/, "just-merged-ff-root-reread-instructions": /--ff-only/ },
  "agent-routing": { "lead-routes-deploy-hop-and-mechanical-waits": /claude\.subagent\.mechanical/ },
  "large-plan": { "etan-asks-only-for-one-way-doors": /@etan/ },
};
function behaviorEvals({ evals }) {
  const errors = [];
  for (const [skill, cases] of Object.entries(EVALS)) {
    for (const [name, key] of Object.entries(cases)) {
      const e = evals[skill].find((x) => x.name === name);
      const said = (a) => (a.description ?? a.text ?? "").trim();
      if (!e?.prompt?.trim() || !e.expected_output?.trim()) { errors.push(`${skill}/${name}: missing`); continue; }
      if (!Array.isArray(e.assertions) || e.assertions.length < 3 || e.assertions.some((a) => said(a).length < 20)) errors.push(`${skill}/${name}: needs >=3 non-empty assertions`);
      else if (!e.assertions.some((a) => key.test(said(a)))) errors.push(`${skill}/${name}: no assertion checks ${key}`);
    }
  }
  return errors;
}

const CHECKS = { rule1, rule2, rule3, behaviorEvals };
test("PR merge law forbids asking Etan to approve or merge", () => {
  const { docs } = loadCorpus();
  for (const rel of ["pr-loop/SKILL.md", "pr-loop/references/merge-and-verification.md"]) {
    expect(flat(docs[rel])).toContain("Never ask Etan to approve or merge a PR");
  }
  const merge = flat(section(docs["pr-loop/references/merge-and-verification.md"], "## Single-Account Review Verdicts"));
  expect(merge).toContain("[Merge Authority](pr-creation.md#merge-authority)");
  expect(merge).toContain("`gh pr merge <N> --merge --match-head-commit <headRefOid you saw green>`");
  expect(merge).toContain("BLOCKED");
});

test("agent-routing states service tier and placement near the top", () => {
  const text = loadCorpus().docs["agent-routing/SKILL.md"];
  const rule = section(text, "## Service tier and placement");
  expect(rule.trim()).not.toBe("");
  expect(text.indexOf("## Service tier and placement")).toBeLessThan(text.indexOf("## Routing rules (SSOT)"));
  for (const instruction of [
    'Claude `fastMode:false`', 'Codex `serviceTier:"default"`',
    "Elevated service requires Etan's explicit request for that task.",
    "Harness examples do not authorize elevated service.", 'workspaceStrategy:{type:"root"}',
    "only worker threads bind worktrees", "Theo's official T3 Code nightly",
    "never build or install T3 from our fork", "Etan, 2026-10-26",
  ]) expect(rule).toContain(instruction);
});

for (const [name, check] of Object.entries(CHECKS)) {
  test(`contract ${name} holds on this tree`, () => expect(check(loadCorpus())).toEqual([]));
}

test("the mechanical role resolves through model-roles, apart from the cheap tier", () => {
  expect(resolveModelRole("claude.subagent.mechanical")).toBeTruthy();
  expect(resolveModelRole("claude.subagent.mechanical")).not.toBe(resolveModelRole("claude.subagent.cheap"));
});

test("trigger phrases for each rule are registered", () => {
  const triggers = (skill) =>
    JSON.parse(readFileSync(path.join(skillsDir, skill, "evals", "trigger-evals.json"), "utf8"))
      .filter((e) => e.should_trigger).map((e) => e.query);
  expect(triggers("pr-loop")).toContain("should I ask Etan before tagging the release?");
  expect(triggers("agent-routing")).toContain("deploy 1.5.66 to both Macs");
  expect(triggers("large-plan")).toContain("merged #812, what now?");
});

// Mutants: each reverses one rule in memory; its check must fail.
const append = (rel, line) => (c) => { c.docs[rel] += `\n\n${line}\n`; };
const replace = (rel, from, to) => (c) => {
  if (!c.docs[rel].includes(from)) throw new Error(`mutant anchor missing in ${rel}: ${from}`);
  c.docs[rel] = c.docs[rel].replace(from, to);
};
const MUTANTS = [
  ["rule1", "a release that waits for Etan", append("pr-loop/references/merge-and-verification.md", "Before the release, ask Etan for approval.")],
  ["rule1", "an install blocked on Etan", append("large-plan/SKILL.md", "Installs wait for Etan's go-ahead.")],
  ["rule1", "the canonical quote reversed", replace("pr-loop/SKILL.md", "upgrades ship without asking.", "upgrades need Etan's approval.")],
  ["rule2", "the lead runs the deploy itself", append("pr-loop/SKILL.md", "The lead runs the deploy hop itself.")],
  ["rule2", "checks and waits handed to the lead", append("agent-routing/SKILL.md", "Checks and waits go to the lead.")],
  ["rule2", "checks and waits handed to the cheap tier", replace("agent-routing/SKILL.md", "claude.subagent.mechanical --field alias", "claude.subagent.cheap --field alias")],
  ["rule3", "the branch guard removed", replace("pr-loop/references/merge-and-verification.md", 'if [ "$BRANCH" != "$DEFAULT" ]; then', 'if false; then')],
  ["rule3", "a failed merge no longer stops", replace("pr-loop/references/merge-and-verification.md", 'merge -q --ff-only "$BASE" ||', 'merge -q --ff-only "$BASE" ;')],
  ["rule3", "an unguarded copy in large-plan", append("large-plan/SKILL.md", "Run `git -C <root> merge --ff-only origin/<default>`.")],
  ["behaviorEvals", "a behavior eval emptied", (c) => { c.evals["pr-loop"].find((e) => e.name === "release-install-ships-while-etan-away").assertions = []; }],
  ["behaviorEvals", "assertions blanked", (c) => { for (const a of c.evals["large-plan"].find((e) => e.name === "etan-asks-only-for-one-way-doors").assertions) a.description = ""; }],
];
for (const [check, label, mutate] of MUTANTS) {
  test(`mutant caught by ${check}: ${label}`, () => {
    const corpus = loadCorpus();
    mutate(corpus);
    expect(CHECKS[check](corpus).length).toBeGreaterThan(0);
  });
}

// Proof pointers and the BLOCKED-with-green step (Codex review r1, 2026-11-02).
// Finding 2: a copied regression summary offered "ratchet row or fail-first test" as a free choice,
// dropping Pick the proof's rule that repos with a ratchet table owe a real-CLI ratchet row.
// Finding 1: the recovery step said to merge only once the PR leaves BLOCKED, which a ruleset-only
// self-review block never does. Presence/absence lint, same LIMIT as above.
const PROOF_COPIES = [
  "CONTRIBUTING.md",
  "skills/golem-powers/large-plan/SKILL.md",
  "skills/golem-powers/cmux-agents/workflows/prompt-audit.md",
  "skills/golem-powers/skill-creator/agents/skill-creator.md",
];
const MERGE_REF = "skills/golem-powers/pr-loop/references/merge-and-verification.md";
const readRepo = (rel) => readFileSync(path.join(root, rel), "utf8");
function proofPointers(read) {
  const errors = [];
  for (const rel of PROOF_COPIES) {
    const text = flat(read(rel));
    if (!text.includes("Pick the proof")) errors.push(`${rel}: no pointer to Pick the proof`);
    if (/ratchet row or (?:a )?fail-first test/i.test(text)) errors.push(`${rel}: regression proof offered as a free choice`);
    if (!text.includes("ratchet row in repos with a ratchet table")) errors.push(`${rel}: regression summary drops the ratchet-table rule`);
  }
  return errors;
}
function blockedGreen(read) {
  const step = flat(section(read(MERGE_REF), "### BLOCKED with every check green"));
  const errors = [];
  if (!step) return ["BLOCKED-with-green step missing"];
  if (!/only the up-to-date rule qualifies for the admin exception/.test(step)) errors.push("step drops the up-to-date-only admin exception");
  if (/merge only once the PR leaves `?BLOCKED/i.test(step)) errors.push("step waits for BLOCKED to clear");
  if (!step.includes("de-duplicate the ids")) errors.push("step re-runs once per check, not once per run");
  if (!step.includes("newest run failed is a real failure")) errors.push("step drops the real-failure stop");
  return errors;
}
test("proof copies point at Pick the proof and keep the ratchet-table rule", () => expect(proofPointers(readRepo)).toEqual([]));
test("BLOCKED-with-green step limits the admin exception", () => expect(blockedGreen(readRepo)).toEqual([]));
const withEdit = (rel, from, to) => (r) => {
  const text = readRepo(r);
  if (r !== rel) return text;
  if (!text.includes(from)) throw new Error(`mutant anchor missing in ${rel}: ${from}`);
  return text.replace(from, to);
};
const POINTER_MUTANTS = [
  [proofPointers, "the old free-choice regression summary", withEdit("CONTRIBUTING.md", "a real-CLI ratchet row in repos with a ratchet table, otherwise a fail-first test on real code", "ratchet row or fail-first test")],
  [proofPointers, "the pointer removed", withEdit("skills/golem-powers/large-plan/SKILL.md", "[Pick the proof](../pr-loop/SKILL.md#pick-the-proof)", "the rules")],
  [blockedGreen, "merge waits for BLOCKED to clear", withEdit(MERGE_REF, "then merge under the rule above.", "then merge only once the PR leaves BLOCKED.")],
  [blockedGreen, "the admin limit removed", withEdit(MERGE_REF, "A remaining protection block needs diagnosis; only the up-to-date rule qualifies for the admin exception.", "")],
  [blockedGreen, "one re-run per check", withEdit(MERGE_REF, "de-duplicate the ids", "keep every id")],
];
for (const [check, label, read] of POINTER_MUTANTS) {
  test(`mutant caught by ${check.name}: ${label}`, () => expect(check(read).length).toBeGreaterThan(0));
}

// Card 5 (Etan, 2026-11-13, via orc): the default lead shape lives in /agent-routing § Lead Topology,
// with his caveat, fitted to canon #5 without restating or changing its numbers. Presence lint, same LIMIT.
const ROUTING = "skills/golem-powers/agent-routing/SKILL.md";
const ITEM_8 = "8. **The lead shape (default, 2026-11-13).**";
// r1253: item 8 only, from its heading line to the next numbered item heading (or the section end),
// so a phrase in a later item cannot satisfy item 8 and a later item's number cannot fail it.
function item8(read) {
  const topology = section(read(ROUTING), "## Lead Topology");
  const at = topology.search(/^8\. \*\*The lead shape \(default, 2026-11-13\)\.\*\*/m);
  if (at < 0) return "";
  const rest = topology.slice(at + ITEM_8.length);
  const next = rest.search(/^\d+\. /m);
  return flat(next < 0 ? rest : rest.slice(0, next));
}
function leadShape(read) {
  const item = item8(read);
  if (!item) return ["Lead Topology has no lead-shape item"];
  const errors = [];
  for (const phrase of [
    "Fable orchestrates a few Opus per domain; Opus hands reading and mechanical work to Sonnet or Haiku.",
    "Sonnet (`claude.subagent.cheap`)", "Haiku (`claude.subagent.mechanical`)",
    "Fable is selected explicitly at each lead launch", "fleet canon #5 owns the numbers; this shape changes none",
    "it depends on the lead, and Saturday's weave should say whether Fables are better as advisers to Opus leads",
    "\"Yeah, I think it depends on the lead,", "but for now I think we should adopt that default\" (Etan, 2026-11-13, dashboard card 5, via orc)",
  ]) if (!item.includes(phrase)) errors.push(`lead shape lacks: ${phrase.slice(0, 50)}`);
  if (/(?:<=|≤|at most|up to)\s*\d/.test(item)) errors.push("lead shape restates a canon #5 number");
  return errors;
}
test("agent-routing adopts the card-5 lead shape with Etan's caveat", () => expect(leadShape(readRepo)).toEqual([]));
const NEXT_ITEM = "\n\n## Goal Contract";
const withNextItem = (body, from, to) => (r) => {
  const text = withEdit(ROUTING, from, to)(r);
  if (r !== ROUTING) return text;
  if (!text.includes(NEXT_ITEM)) throw new Error(`mutant anchor missing in ${ROUTING}: ${NEXT_ITEM}`);
  return text.replace(NEXT_ITEM, `\n9. **Next item.** ${body}${NEXT_ITEM}`);
};
const CANON_PHRASE = "fleet canon #5 owns the numbers; this shape changes none";
for (const [label, read] of [
  ["the caveat removed", withEdit(ROUTING, "it depends on the lead, and Saturday's weave", "Saturday's weave")],
  ["a canon number restated", withEdit(ROUTING, "at most canon #5's `claude.judgment` worker cap", "at most 2")],
  ["a required phrase moved into the next item", withNextItem(`${CANON_PHRASE}.`, CANON_PHRASE, "the canon owns the caps")],
]) test(`mutant caught by leadShape: ${label}`, () => expect(leadShape(read).length).toBeGreaterThan(0));
test("leadShape ignores a later item's own number", () =>
  expect(leadShape(withNextItem("Run at most 4 of these at once.", ITEM_8, ITEM_8))).toEqual([]));

// Lead self-snooze (Etan, 2026-11-27, via orc): after the turn-end children sweep, a lead with nothing
// of its own running snoozes its OWN thread to the next thing it expects, and never settles itself.
// Workers and scheduled-task threads already had this; leads did not. Presence lint, same LIMIT: it pins
// the mechanics (section, command, exceptions), not the prose; meaning is gated by large-plan evals #46-#49.
const LARGE_PLAN = "skills/golem-powers/large-plan/SKILL.md";
const SNOOZE_RULE = "**Then your own thread.**";
function leadSelfSnooze(read) {
  const turnEnd = flat(section(read(LARGE_PLAN), "## At every turn end (lead)"));
  if (!turnEnd) return ["large-plan has no lead turn-end section"];
  const at = turnEnd.indexOf(SNOOZE_RULE);
  if (at < 0) return ["lead turn-end has no own-thread rule"];
  const rule = turnEnd.slice(at);
  const errors = [];
  if (!/t3_thread_organize \{action: "snooze", threadId: <your own threadId>/.test(rule)) errors.push("rule lacks the own-threadId snooze");
  if (!/\bnever settle your own lead thread\b/i.test(rule)) errors.push("rule lacks never-settle-yourself");
  if (/\bsettle your own lead thread\b/i.test(rule.replace(/never settle your own lead thread/gi, ""))) errors.push("rule tells the lead to settle itself");
  if (!/Etan snoozed your thread himself[^.]*\(#7 there\)/.test(rule)) errors.push("rule lacks the #7 Etan-snooze exception");
  const mail = rule.match(/[^.]*\baddressed-mail waiter\b[^.]*\./)?.[0] ?? "";
  if (!/\bnever keeps you awake\b/.test(mail) || !/\bstays armed\b/.test(mail)) errors.push("rule does not exempt the standing mail waiter and keep it armed");
  if (/\bwakes a snoozed thread\b|\bblocks no delivery\b/i.test(rule)) errors.push("rule promises delivery through a snooze");
  return errors;
}
test("large-plan turn end snoozes the lead's own idle thread", () => expect(leadSelfSnooze(readRepo)).toEqual([]));
for (const [label, read] of [
  ["the rule removed", withEdit(LARGE_PLAN, SNOOZE_RULE, "**Then nothing.**")],
  ["the rule moved out of the turn-end section", withEdit(LARGE_PLAN, `\n4. ${SNOOZE_RULE}`, `\n\n## Moved\n${SNOOZE_RULE}`)],
  ["the lead settles itself", withEdit(LARGE_PLAN, "Never settle your own lead thread: the seat stays open.", "Then settle your own lead thread.")],
  ["Etan's own snooze overridden", withEdit(LARGE_PLAN, "If Etan snoozed your thread himself, leave it as he left it (#7 there).", "Re-snooze it even if Etan snoozed it.")],
  ["the mail waiter counted as active work", withEdit(LARGE_PLAN, "it never keeps you awake, and it stays armed", "it counts as running, so stay awake")],
  ["a delivery promise restored", withEdit(LARGE_PLAN, "Snooze is sidebar state, not a wake:", "An armed waiter still wakes a snoozed thread:")],
]) test(`mutant caught by leadSelfSnooze: ${label}`, () => expect(leadSelfSnooze(read).length).toBeGreaterThan(0));
