import { expect, test } from "bun:test";
import { readFileSync } from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";
import { resolveModelRole } from "../model-roles.mjs";

const here = path.dirname(fileURLToPath(import.meta.url));
const root = path.join(here, "..", "..");
const skillsDir = path.join(root, "skills", "golem-powers");
const SKILLS = ["pr-loop", "large-plan", "agent-routing"];

function loadCorpus() {
  const evals = {};
  for (const skill of SKILLS) {
    evals[skill] = JSON.parse(readFileSync(path.join(skillsDir, skill, "evals", "evals.json"), "utf8")).evals;
  }
  return { evals };
}

test("thread-group evals cover open workers, ungrouping, and local evidence", () => {
  const { evals } = loadCorpus();
  const localGrouping = /other Mac.+gate passes only an exact entry.+cannot read that Mac's threads.+any other group stays refused/i;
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

const CHECKS = { behaviorEvals };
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

const MUTANTS = [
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
