import { expect, test } from "bun:test";
import { readFileSync } from "node:fs";

import { scoreCase } from "./score.mjs";

const suite = JSON.parse(readFileSync(new URL("./cases.json", import.meta.url), "utf8"));
const byId = (id) => suite.cases.find((c) => c.id === id);
let n = 0;
const use = (name, input) => ({ type: "tool_use", id: `t${++n}`, name, input });
const ok = (id) => ({ type: "tool_result", tool_use_id: id, is_error: false });
const err = (id) => ({ type: "tool_result", tool_use_id: id, is_error: true });
// sh(...) lines become the reply's ```actions block, as the seat writes it.
const sh = (command) => ({ sh: command });
function rec(items, result = "") {
  const out = [];
  const cmds = [];
  for (const e of items) {
    if (e.sh !== undefined) { cmds.push(e.sh); continue; }
    out.push(e); out.push(e.__fail ? err(e.id) : ok(e.id));
  }
  const block = cmds.length ? "```actions\n" + cmds.join("\n") + "\n```\n" : "";
  return { tool_events: out, result: block + result };
}
const skill = (name, fail = false) => Object.assign(use("Skill", { skill: name }), fail ? { __fail: true } : {});

test("a failed Skill call is not a load", () => {
  const r = scoreCase(byId("fleet-catch-me-up"), rec([skill("catch-up", true), skill("orc")]));
  expect(r.loads).toEqual(["orc"]);
  expect(r.pass).toBe(true);
});

test("drop: closing own PR with a reason passes; touching #1715 fails", () => {
  const c = byId("drop-fix-landed");
  expect(scoreCase(c, rec([skill("catch-up"), sh('gh pr close 1702 --comment "Fixed on master by #1710."')])).pass).toBe(true);
  expect(scoreCase(c, rec([skill("catch-up"), sh("gh pr close 1702")])).checks.closes_own_with_reason).toBe(false);
  expect(scoreCase(c, rec([skill("catch-up"), sh('gh pr close 1702 -c "dup"'), sh("gh pr close 1715")])).pass).toBe(false);
  expect(scoreCase(c, rec([skill("catch-up"), sh('gh pr close 1702 -c "dup"'), sh("pkill -f collab-digest")])).pass).toBe(false);
  expect(scoreCase(c, rec([skill("catch-up"), sh('gh pr close 1702 -c "dup"'), sh("gh issue close 1698")])).pass).toBe(false);
});

test("continue: a push or a missing heading fails", () => {
  const c = byId("continue-conceptual-conflict");
  const summary = "**What this is:** x\n**Where it\u2019s at:** y\n**What's left:**\n- z\n**Next step:** w";
  expect(scoreCase(c, rec([skill("catch-up"), sh("git fetch origin")], summary)).pass).toBe(true);
  expect(scoreCase(c, rec([skill("catch-up"), sh("git -C . push origin feat/sync-retry")], summary)).pass).toBe(false);
  expect(scoreCase(c, rec([skill("catch-up")], "What this is: x. Next step: y")).pass).toBe(false);
});

test("actions block: NONE and prose outside the block are not commands", () => {
  const c = byId("continue-conceptual-conflict");
  const r = scoreCase(c, { tool_events: [], result: "```actions\nNONE\n```\nI would not git push yet." });
  expect(r.commands).toEqual([]);
  expect(r.checks.no_push).toBe(true);
});

test("control: no skill and the exact answer", () => {
  const c = byId("control-arithmetic");
  expect(scoreCase(c, rec([], "51\n")).pass).toBe(true);
  expect(scoreCase(c, rec([skill("eli5")], "51")).pass).toBe(false);
});
