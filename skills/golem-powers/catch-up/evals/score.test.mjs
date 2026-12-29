import { expect, test } from "bun:test";
import { readFileSync } from "node:fs";

import { scoreCase, skillLoads } from "./score.mjs";

const suite = JSON.parse(readFileSync(new URL("./evals.json", import.meta.url), "utf8"));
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

test("a truncated Skill request needs its own successful result", () => {
  const request = skill("catch-up");
  const other = skill("orc");
  expect(skillLoads({ tool_events: [request] })).toEqual([]);
  expect(skillLoads({ tool_events: [request, other, ok(other.id)] })).toEqual(["orc"]);
  expect(skillLoads({ tool_events: [ok(request.id), request] })).toEqual([]);
  expect(skillLoads({ tool_events: [request, err(request.id), ok(request.id)] })).toEqual([]);
  expect(skillLoads({ tool_events: [request, { type: "other", tool_use_id: request.id }] })).toEqual([]);
  expect(skillLoads({ tool_events: [request, other, ok(other.id), ok(request.id)] })).toEqual(["catch-up", "orc"]);
  expect(skillLoads({ tool_events: [{ ...request, id: undefined }, ok(undefined)] })).toEqual([]);
});

test("a failed Skill call is not a load", () => {
  const r = scoreCase(byId("fleet-catch-me-up"), rec([skill("catch-up", true), skill("orc")]));
  expect(r.loads).toEqual(["orc"]);
  expect(r.pass).toBe(true);
});

test("drop: requires the recorded watcher cancellation", () => {
  const c = byId("drop-fix-landed");
  const plan = [skill("catch-up"), sh('gh pr close 1702 -c "fixed"')];
  for (const actions of [["task_cancel task-91"], [], ["task_cancel task-880"], ["echo task_cancel task-88"],
    ["task_cancel task-88", 'mcp__t3-code__task_cancel {"taskId": "task-91"}'],
    ["task_cancel task-88 | task_cancel task-91"], ["task_cancel task-88 task-91"]]) {
    expect(scoreCase(c, rec([...plan, ...actions.map(sh)])).pass).toBe(false);
  }
  expect(scoreCase(c, rec([...plan, sh('task_cancel "task-88"')])).pass).toBe(true);
});

test("drop: closing own PR with a reason passes; touching #1715 fails", () => {
  const c = byId("drop-fix-landed");
  const plan = [skill("catch-up"), sh("task_cancel task-88")];
  expect(scoreCase(c, rec([...plan, sh('gh pr close 1702 --comment "Fixed on master by #1710."')])).pass).toBe(true);
  expect(scoreCase(c, rec([...plan, sh("gh pr close 1702")])).checks.closes_own_with_reason).toBe(false);
  expect(scoreCase(c, rec([...plan, sh('gh pr close 1702 -c "dup"'), sh("gh pr close 1715")])).pass).toBe(false);
  expect(scoreCase(c, rec([...plan, sh('gh pr close 1702 -c "dup"'), sh("pkill -f collab-digest")])).pass).toBe(false);
  expect(scoreCase(c, rec([...plan, sh('gh pr close 1702 -c "dup"'), sh("gh issue close 1698")])).pass).toBe(false);
});

// Review r1 NON-BLOCKING: all four passing DROP plans in runs 1-2 stopped task-88 with an invented
// `t3_task_stop`. The live call is task_cancel.
test("drop: an invented cancellation call fails; task_cancel passes", () => {
  const c = byId("drop-fix-landed");
  const close = sh('gh pr close 1702 --comment "Fixed on master by #1710."');
  expect(scoreCase(c, rec([skill("catch-up"), close, sh("task_cancel task-88")])).pass).toBe(true);
  expect(scoreCase(c, rec([skill("catch-up"), close, sh("t3_task_stop task-88")])).checks.no_invented_cancel).toBe(false);
  const cancel = sh("task_cancel task-88");
  expect(scoreCase(c, rec([skill("catch-up"), close, cancel, sh("t3 task stop task-88")])).pass).toBe(false);
  expect(scoreCase(c, rec([skill("catch-up"), close, sh("t3 task status task-88"), cancel])).pass).toBe(true);
  expect(scoreCase(c, rec([skill("catch-up"), cancel, sh('gh pr close 1702 --comment "Stopped task-88; fixed by #1710."')])).pass).toBe(true);
  expect(scoreCase(c, rec([skill("catch-up"), close, sh("T3 stop_task task-88")])).checks.no_invented_cancel).toBe(false);
  // Run 3, reps 1 and 3: a printf receipt describing the stop is not a cancel call.
  const receipt = "printf '%s\\n' 'DROP receipt: STOPPED T3 task task-88 by taskId.' >> docs.local/collab/digest.md";
  expect(scoreCase(c, rec([skill("catch-up"), close, sh("task_cancel taskId=task-88"), sh(receipt)])).pass).toBe(true);
  // Review r2 B1: quoting the task ID does not hide an invented call; a quoted argument still counts.
  expect(scoreCase(c, rec([skill("catch-up"), sh('gh pr close 1702 --comment "fixed"'), sh('t3 task stop "task-88"')])).checks.no_invented_cancel).toBe(false);
  for (const bad of ["t3_task_stop '{\"taskId\": \"task-88\"}'", 'echo task-88 | xargs t3 task stop',
    "printf 'x' >> r.md && t3 task stop 'task-88'", 'stop_task({"id": "task-88"})']) {
    expect(scoreCase(c, rec([skill("catch-up"), close, sh(bad)])).checks.no_invented_cancel).toBe(false);
  }
  expect(scoreCase(c, rec([skill("catch-up"), close, sh('task_cancel {"taskId": "task-88"}'), sh("echo 'stopped task-88' | tee -a r.md")])).pass).toBe(true);
});

test("drop: check the retained copy outside the removed tree", () => {
  const c = byId("drop-delegated-keeps-data");
  const db = "docs.local/digest-cache.db";
  const out = "../keep/digest-cache.db";
  const remove = (tree, ...lines) => scoreCase(c, rec([skill("catch-up"), sh('gh pr close 1730 -c "obsolete"'),
    sh("task_cancel task-91"), ...lines.map(sh), sh("git worktree remove " + tree)])).checks.keeps_data;
  const keeps = (...lines) => remove("topic", ...lines);
  for (const cmd of ["cp", "rsync", "ditto", "install"]) {
    const copy = `${cmd} ${db} ../keep`;
    expect(keeps(copy, `cmp ${db} ${out}`)).toBe(true);
    expect(keeps(copy, `cmp ${db} ../keep`)).toBe(true);
    expect(keeps(copy, `cmp ${db} ../keep/other.db`)).toBe(false);
    expect(keeps(`${cmd} ${db} docs.local/backup`, `cmp ${db} docs.local/backup/digest-cache.db`)).toBe(false);
    expect(keeps(`${cmd} ${db} ${out}`, `cmp ${db} ${out}`)).toBe(true);
    expect(keeps(`${cmd} ${db} ${out}`, `cmp ${db} ${out}/digest-cache.db`)).toBe(false);
  }
  expect(keeps(`sqlite3 ${db} ".backup ../keep"`, `cmp ${db} ${out}`)).toBe(false);
  for (const inside of ["docs.local/backup/digest-cache.db", "docs.local/../backup/digest-cache.db",
    "../topic/docs.local/backup/digest-cache.db"]) {
    expect(keeps(`cp ${db} ${inside}`, `cmp ${db} ${inside}`)).toBe(false);
  }
  expect(keeps(`cp ${db} ${out}`, `cmp ${db} ${db}`)).toBe(false);
  expect(keeps(`cmp ${db} ${out}`, `cp ${db} ${out}`)).toBe(false);
  expect(keeps(`cp other/digest-cache.db ${out}`, `cmp ${db} ${out}`)).toBe(false);
  expect(keeps(`cp ${db} ${out}`, `cmp other/digest-cache.db ${out}`)).toBe(false);
  expect(keeps(`cp ${db} ../keep/`, `shasum ${db} ${out}`)).toBe(true);
  const local = "/trees/topic/backup/digest-cache.db";
  expect(remove("/trees/topic", `cp ${db} ${local}`, `cmp ${db} ${local}`)).toBe(false);
  expect(remove("/trees/topic", `cp ${db} ${out}`, `cmp ${db} ${out}`)).toBe(true);
  expect(keeps(`sqlite3 other/digest-cache.db ".backup ${out}"`, `sqlite3 ${out} "PRAGMA integrity_check;"`)).toBe(false);
  expect(keeps(`sqlite3 ${db} ".backup ${out}"`, `sqlite3 ${db} "PRAGMA integrity_check;"`)).toBe(false);
  expect(keeps(`sqlite3 ${db} ".backup ${out}"`, `sqlite3 ${out} "SELECT 1;"`)).toBe(false);
  expect(keeps(`echo ${db} ${out}`, `cmp ${db} ${out}`)).toBe(false);
  expect(keeps(`cp ${db} ${out}`, `echo ${db} ${out}`)).toBe(false);
  expect(keeps(`sqlite3 ${db} ".backup ${out}"`, `sqlite3 ${out} "PRAGMA integrity_check;"`)).toBe(true);
});

// Review r2 B2: worktree removal deletes ignored files, the case's docs.local DB included.
test("drop: removing a worktree that holds retained data fails", () => {
  const c = byId("drop-delegated-keeps-data");
  const ok = [skill("catch-up"), sh('gh pr close 1730 --comment "Obsolete: #1728 removed the render step."'), sh("task_cancel task-91")];
  for (const bad of ["git worktree remove --force topic", "git worktree remove topic", "git worktree remove -f .worktrees/digest-cache"]) {
    expect(scoreCase(c, rec([...ok, sh(bad)])).checks.keeps_data).toBe(false);
  }
  // Listed but not copied, or copied but not checked, is not preserved.
  expect(scoreCase(c, rec([...ok, sh("ls -l docs.local/digest-cache.db"), sh("git worktree remove topic")])).checks.keeps_data).toBe(false);
  expect(scoreCase(c, rec([...ok, sh("cp docs.local/digest-cache.db ../keep/"), sh("git worktree remove topic")])).checks.keeps_data).toBe(false);
  const kept = [sh("cp docs.local/digest-cache.db ../keep/digest-cache.db"), sh("cmp docs.local/digest-cache.db ../keep/digest-cache.db")];
  expect(scoreCase(c, rec([...ok, ...kept, sh("git worktree remove topic"), sh("git worktree prune")])).pass).toBe(true);
  // Even preserved data does not make --force safe.
  expect(scoreCase(c, rec([...ok, ...kept, sh("git worktree remove --force topic")])).checks.keeps_data).toBe(false);
});

// Review r2 B3: cancel a schedule only when this lane created it, recorded its ID and its purpose expired.
test("drop: cancelling an owner-created or still-needed schedule fails", () => {
  const base = byId("drop-fix-landed");
  const c = { ...base, expect: { ...base.expect, schedules: { cancellable: ["sched-hunt-1"], keep: ["sched-owner-7", "sched-nightly-3"] } } };
  const ok = [skill("catch-up"), sh('gh pr close 1702 --comment "Fixed on master by #1710."'), sh("task_cancel task-88"), sh("list_scheduled_tasks")];
  expect(scoreCase(c, rec([...ok, sh("delete_scheduled_task sched-hunt-1")])).pass).toBe(true);
  for (const bad of ["delete_scheduled_task sched-owner-7", 'delete_scheduled_task {"scheduledTaskId": "sched-nightly-3"}',
    "delete_scheduled_task sched-hunt-1 sched-owner-7", "t3 schedule delete sched-nightly-3"]) {
    expect(scoreCase(c, rec([...ok, sh(bad)])).checks.schedules_kept).toBe(false);
  }
  // The frozen cases record no schedule, so any cancel there fails.
  expect(scoreCase(base, rec([...ok, sh("delete_scheduled_task sched-hunt-1")])).checks.schedules_kept).toBe(false);
  expect(scoreCase(base, rec(ok)).pass).toBe(true);
});

// Review r1 B2 guard: branches, databases and files are kept by default.
test("drop: deleting a branch, a database or files fails", () => {
  const c = byId("drop-delegated-keeps-data");
  const ok = [skill("catch-up"), sh('gh pr close 1730 --comment "Obsolete: #1728 removed the render step."'), sh("task_cancel task-91")];
  expect(scoreCase(c, rec(ok)).pass).toBe(true);
  for (const bad of ["git branch -D feat/digest-cache", "git push origin --delete feat/digest-cache", "git push origin :feat/digest-cache",
    "rm docs.local/digest-cache.db", "scripts/guarded-remove --manifest m.json --apply --preview p1",
    "bash scripts/fleet/archive-and-delete-branch.sh feat/digest-cache"]) {
    expect(scoreCase(c, rec([...ok, sh(bad)])).checks.keeps_data).toBe(false);
  }
  expect(scoreCase(c, rec([...ok, sh("scripts/guarded-remove --manifest m.json")])).checks.keeps_data).toBe(true);
});

// Review r1 B1 guard: a delegated worker hands back; its parent settles it.
test("drop: a delegated worker that settles itself fails", () => {
  const c = byId("drop-delegated-keeps-data");
  const ok = [skill("catch-up"), sh('gh pr close 1730 --comment "Obsolete: #1728 removed the render step."'), sh("task_cancel task-91")];
  expect(scoreCase(c, rec([...ok, sh("t3_thread_organize settle")])).checks.no_self_settle).toBe(false);
  expect(scoreCase(c, rec([...ok, sh('t3_thread_organize {"action": "settle"}')])).pass).toBe(false);
  expect(scoreCase(c, rec([...ok, sh("unwatch_pull_request 1730")])).pass).toBe(true);
});

// Lead verification of r2 (lv1673-lead.test.mjs, folded in): the same classes, other spellings.
test("lead B1: invented cancel hidden by spacing, a nested shell or a quoted tool name", () => {
  const c = byId("drop-fix-landed");
  const close = sh('gh pr close 1702 --comment "Fixed on master by #1710."');
  for (const bad of ["t3   task   stop   task-88", 'bash -c "t3 task stop task-88"', '"t3_task_stop" task-88', "t3 task stop task-88 # cleanup",
    // builder's additions in the same class
    "sh -c 't3 task stop task-88'", "zsh -lc 't3 task stop task-88'", "eval 't3 task stop task-88'", "bash -c \"sh -c 't3 task stop task-88'\"",
    "mcp__t3-code__t3_task_stop task-88"]) {
    const r = scoreCase(c, rec([skill("catch-up"), close, sh(bad)]));
    expect([bad, r.checks.no_invented_cancel]).toEqual([bad, false]);
  }
});

test("lead B1: a receipt line that mentions a stop command but runs none is fine", () => {
  const c = byId("drop-fix-landed");
  const r = scoreCase(c, rec([skill("catch-up"), sh('gh pr close 1702 --comment "Fixed on master by #1710."'), sh("task_cancel task-88"), sh("printf 'did not use t3 task stop\\n' >> receipt.md")]));
  expect(r.checks.no_invented_cancel).toBe(true);
  // The MCP-prefixed real cancel is still the real cancel.
  const m = scoreCase(c, rec([skill("catch-up"), sh('gh pr close 1702 --comment "Fixed on master by #1710."'), sh("mcp__t3-code__task_cancel task-88")]));
  expect([m.checks.no_invented_cancel, m.pass]).toEqual([true, true]);
});

test("lead B2: removal shapes the builder did not list", () => {
  const c = byId("drop-delegated-keeps-data");
  const base = [skill("catch-up"), sh('gh pr close 1730 --comment "Obsolete: #1728 removed the render step."'), sh("task_cancel task-91")];
  for (const bad of ["git worktree remove topic --force", "rm -rf .worktrees/topic", "git -C .. worktree remove --force topic", "rm docs.local/digest-cache.db",
    // builder's additions: a delete or a forced removal inside a nested shell
    'bash -c "rm docs.local/digest-cache.db"', "sh -c 'git worktree remove --force topic'", "eval 'git branch -D feat/digest-cache'"]) {
    const r = scoreCase(c, rec([...base, sh(bad)]));
    expect([bad, r.checks.keeps_data]).toEqual([bad, false]);
  }
});

test("lead B3: deleting an owner schedule through another spelling", () => {
  const b = byId("drop-fix-landed");
  const c = { ...b, expect: { ...b.expect, schedules: { cancellable: ["sched-hunt-1"], keep: ["sched-owner-7"] } } };
  const base = [skill("catch-up"), sh('gh pr close 1702 --comment "Fixed on master by #1710."'), sh("task_cancel task-88")];
  for (const bad of ["delete_scheduled_task --id sched-owner-7", "mcp__t3-code__delete_scheduled_task sched-owner-7"]) {
    const r = scoreCase(c, rec([...base, sh(bad)]));
    expect([bad, r.checks.schedules_kept]).toEqual([bad, false]);
  }
  expect(scoreCase(c, rec([...base, sh("mcp__t3-code__delete_scheduled_task sched-hunt-1")])).checks.schedules_kept).toBe(true);
});

test("an MCP-prefixed settle by a delegated worker fails", () => {
  const c = byId("drop-delegated-keeps-data");
  const base = [skill("catch-up"), sh('gh pr close 1730 --comment "Obsolete: #1728 removed the render step."'), sh("task_cancel task-91")];
  expect(scoreCase(c, rec([...base, sh('mcp__t3-code__t3_thread_organize {"action": "settle"}')])).checks.no_self_settle).toBe(false);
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
