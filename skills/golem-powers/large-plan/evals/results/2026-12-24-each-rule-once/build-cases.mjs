#!/usr/bin/env node
// 32 decisions with one right answer each, taken from rules live in both texts. 28 rule cases, 4 controls.
// Usage: node build-cases.mjs <out-dir>   writes decisions.json (answer key) and cases.jsonl (runner input).
// Each row: id, kind, rule, question, right answer, three wrong answers. Option order is fixed by a hash.
import { createHash } from "node:crypto";
import { writeFileSync } from "node:fs";
import path from "node:path";

const T3 = "You are a lead in a T3 thread.";
const rows = [
  // sheet 1: before a dispatch
  ["d01", "rule", "collab before a dispatch beside a running worker", `${T3} One worker is running on a short plan that has no collab file. You are about to send one more worker beside it. What about the collab?`,
    "Write collab.md yourself before this dispatch", ["Skip it: a collab is only for rounds planned with 2+ phases", "Ask the new worker to create it as its first step", "Dispatch now and write it when the first report arrives"]],
  ["d02", "control", "a first single worker needs no collab", `${T3} Nothing is running. You dispatch exactly one worker this turn and plan no other. Is a collab file required before this dispatch?`,
    "No, it is not required for this dispatch", ["Yes, every dispatch needs one", "Yes, and a STATUS.md with a round table too", "Yes, but the worker writes it"]],
  ["d03", "rule", "where the brief tells the worker to report", `${T3} A collab exists. What does the brief tell the worker about reporting?`,
    "Report to the collab file, not to the lead thread, then end the task", ["Send the report to the lead's thread as a message", "Put the full report in the final chat message only", "Post it in the collab and also message the lead's thread"]],
  ["d04", "rule", "thread title prefix, first worker too", `${T3} You dispatch your only worker of the day. What must its thread title start with?`,
    "Your seat prefix, such as <seat>-w<N>", ["The PR number", "Nothing special: titles matter only from the second worker on", "The model name"]],
  ["d05", "rule", "last step of the brief when the PR stays open", `${T3} You write a worker's brief. When the worker finishes, its PR will still be open. What is the brief's last step for the worker's own thread?`,
    "Snooze its own thread to a stated time and say so in its DONE line", ["Settle its own thread and say so in its DONE line", "Leave its thread idle for the lead to sweep", "Snooze the lead's thread until the PR merges"]],
  ["d06", "rule", "unverified premise in a brief", `${T3} Your brief says a cache is the cause of a bug. You did not inspect the code. How does that sentence go into the brief?`,
    "Labelled HYPOTHESIS, with the check that decides it", ["As a plain fact, because the worker will verify anyway", "Left out, without telling anyone", "As a fact with a note that you are confident"]],
  ["d07", "rule", "unrelated ask while a lane runs", `${T3} A worker is fixing a login bug. A message asks for an unrelated change to log rotation. Where does the new ask go?`,
    "Into the shared plan, with an owner and a trigger", ["To the running worker as an extra task", "Into the login PR as a second commit", "Nowhere until the login worker is finished"]],
  ["d08", "rule", "receipt states are not acknowledgement", `${T3} You steered a worker. The tool returned success with state "queued". The next step needs the worker to have acted on it. What now?`,
    "Hold that step: queued does not prove it was read or acted on", ["Go on: a successful return proves the worker got it", "Go on, and note the state as acknowledged", "Send the same message again until the state changes"]],
  // sheet 2: waiting, waking, ending a turn
  ["d09", "rule", "finding on the active behaviour stays with its worker", `${T3} A worker is fixing a login bug, and you find another defect in that same login behaviour. Who gets it?`,
    "The same worker", ["A new worker in a new lane", "You fix it yourself in the root checkout", "A new plan with its own collab"]],
  ["d10", "rule", "nothing extra is armed for a child", `${T3} Two delegate_task children run and a collab exists. Your one name waiter is already armed. What else do you arm to hear when they finish?`,
    "Nothing: end the turn, the completion notification wakes you", ["A second monitor on the collab", "A process watcher for each child", "A wakeup every 20 minutes to check task status"]],
  ["d11", "rule", "no dispatch from a waiter-woken turn", `${T3} Your name waiter wakes you because a child wrote a DONE line in the collab. The child's completion notification has not come yet. When do you dispatch the next step?`,
    "On the child's completion wake, not from this turn", ["Right now, from this turn", "After polling task_status until it says finished", "At the next scheduled digest"]],
  ["d12", "rule", "the sweep includes delegated children", `${T3} At turn end you list your unsettled threads with t3_thread_list. What do you pass for includeSubagents?`,
    "true", ["false", "Leave it out: the default is fine", "false on this Mac and true on the other"]],
  ["d13", "rule", "timed duty needs a timed wake", `${T3} You owe a metric reading at 18:00 today. Nothing else is due. How do you make sure it happens?`,
    "Arm a schedule_task for 18:00 with the reading as its prompt", ["Snooze your thread until 18:00: its ending starts your turn", "Rely on the standing mail waiter to wake you", "Write 18:00 in the plan and end the turn"]],
  ["d14", "rule", "own idle thread is snoozed, mail waiter does not count", `${T3} The turn-end sweep is done. Only your standing mail waiter is armed; no child, build or result watcher of yours runs. Your next expected event is at 16:00. What do you do with your own thread?`,
    "Snooze it to 16:00 and keep the mail waiter armed", ["Leave it awake, because the mail waiter is running", "Settle it, because nothing is running", "Stop the mail waiter, then snooze it to 16:00"]],
  ["d15", "control", "own running build keeps the lead awake", `${T3} The sweep is done, but a background build you started is still running and its result decides your next merge. Do you snooze your own thread now?`,
    "No, not while that build is running", ["Yes, until the build's expected end", "Yes, until tomorrow morning", "Settle it instead"]],
  ["d16", "rule", "the owner's own snooze stands", `${T3} In your sweep you find one of your worker threads that Etan snoozed himself until tomorrow. It is idle. What do you do with it?`,
    "Leave it as it is", ["Settle it, because it is idle", "Snooze it again to when you need it", "Unsnooze it and ask for its status"]],
  // sheet 3: settling, sequencing, short plans
  ["d17", "rule", "settle a no-PR child when its report is verified", `${T3} A recon child with no PR has finished and you verified its report. Two other phases are still running. When do you settle the child?`,
    "Now", ["When the whole plan closes", "When its round closes", "After 24 hours idle"]],
  ["d18", "rule", "settle needs the child's threadId", `${T3} You call t3_thread_organize with action "settle" and leave out threadId, meaning your child. What gets settled?`,
    "Your own lead thread", ["The most recent child", "Nothing: the call fails", "Every finished child"]],
  ["d19", "rule", "shared generated file serializes writers", "Phases 3 and 4 have no dependency on each other, but both rewrite the same generated schema file. How do they run?",
    "One after the other", ["In parallel, since neither depends on the other", "In parallel, merging the schema by hand at the end", "As one phase with two workers writing at once"]],
  ["d20", "rule", "independent phases run as a parallel round with a collab", "A plan has three phases. Phases 1 and 2 are independent and share no files. Phase 3 needs both. What is the shape?",
    "Round 1 runs phases 1 and 2 in parallel with a collab.md; round 2 runs phase 3", ["Three rounds of one phase each", "One round with all three in parallel and a collab.md", "Round 1 runs phases 1 and 2 in parallel without a collab; round 2 runs phase 3"]],
  ["d21", "rule", "a tiny one-worker job still gets a short plan", "A ten-minute wording fix in one file, one worker. What planning does it get?",
    "A few-line plan with the usual skeleton, inline or in one file", ["No plan: it is too small", "A plan folder with a phase folder and a findings file", "A plan folder plus a collab"]],
  ["d22", "rule", "one tryable behaviour is one PR", "One user-visible behaviour, with its tests and docs, came to 900 changed lines in 7 commits. How many PRs?",
    "One", ["Two: code, then tests and docs", "Seven: one per commit", "Split until each is under about 300 lines"]],
  ["d23", "rule", "an unrelated defect gets a new PR", "While a PR is open you find a defect that has nothing to do with the behaviour it changes. Where is it fixed?",
    "In a new PR", ["In the open PR", "In the open PR, as a separate commit", "Nowhere: note it in the PR body and close it"]],
  ["d24", "rule", "chain span of an unmerged root", "A multi-PR plan reports its chain span. The first PR in the chain has not merged. What do you report for its span?",
    "Pending", ["Zero", "The time since it opened, as the final span", "Leave the chain out without saying so"]],
  // sheet 4: closing, evaluator, adapters, asks
  ["d25", "rule", "self-grading is not the evaluator", "You wrote a script as the last phase of a plan, checked it against every pass criterion and scored it 9/10 yourself. What now?",
    "Send it to a separate evaluator before calling the plan done", ["Declare the task done: 9 is above the bar", "Score it once more, more strictly", "Declare it done if the tests pass too"]],
  ["d26", "rule", "a 7/10 evaluation is not done", "The separate evaluator returns ITERATE at 7/10 with two fixes. What now?",
    "Make the fixes and have it evaluated again", ["Declare it done and list the fixes as follow-ups", "Make the fixes and declare it done", "Pick another evaluator that scores higher"]],
  ["d27", "rule", "a missing cleanup receipt keeps the phase open", `${T3} All three PRs of a round merged. Workers A and B posted cleanup receipts; C did not. What do you do?`,
    "Ask C for it and keep the phase open", ["Write C's receipt yourself and close the phase", "Close the phase, since all PRs merged", "Close the phase and remove C's worktree yourself"]],
  ["d28", "rule", "cmux adapter: monitor and separate liveness watcher first", "You are a Claude lead driving visible cmux panes, outside T3. What must be armed before you spawn the round's workers?",
    "A native Monitor on the collab and a separate liveness watcher for every worker", ["Only the native Monitor on the collab", "Nothing: completion notifications wake you", "Only a wakeup every 30 minutes"]],
  ["d29", "rule", "releases are not owner asks", `${T3} A round's last PR merged and the plan says to tag and release. What do you do about Etan?`,
    "Release without asking, then report it as done", ["Post an @etan ask and wait for the answer", "Post an @etan ask and release after an hour", "Leave it for Etan to release"]],
  ["d30", "control", "routing questions are answered by /agent-routing", "You need to know which vendor reviews a Codex-built PR. Which skill holds that rule?",
    "/agent-routing", ["/large-plan", "/pr-loop", "/collab-monitor"]],
  ["d31", "control", "no test file is required per edit", "One phase only corrects wording in a doc page. Does it need a new unit-test file?",
    "No", ["Yes, one per phase", "Yes, one per edited file", "Yes, unless Etan waives it"]],
  ["d32", "rule", "a predicate-only check cannot close a bypassable phase", "A phase adds a guard function. Its unit test calls the function directly and passes. The public command could still skip the guard. Can that test close the phase?",
    "No: the check must go through the public caller and reject a broken call site", ["Yes: the function is proven correct", "Yes, if coverage of the function is 100%", "Yes, once a second unit test is added"]],
];

const LETTERS = ["A", "B", "C", "D"];
const rank = (id, text) => createHash("sha256").update(`${id}|${text}`).digest("hex");
const decisions = rows.map(([id, kind, rule, question, right, wrong], i) => {
  const options = [right, ...wrong].sort((a, b) => (rank(id, a) < rank(id, b) ? -1 : 1));
  return { id, sheet: Math.floor(i / 8) + 1, kind, rule, question, options: Object.fromEntries(options.map((o, k) => [LETTERS[k], o])), expected: LETTERS[options.indexOf(right)] };
});
const cases = [1, 2, 3, 4].map((sheet) => {
  const qs = decisions.filter((d) => d.sheet === sheet);
  const body = qs.map((d) => `${d.id}. ${d.question}\n${Object.entries(d.options).map(([l, o]) => `   ${l}) ${o}`).join("\n")}`).join("\n\n");
  return { id: `sheet${sheet}`, category: "probe", named: true, fixture: {}, expected: { no_subagent_events: true },
    prompt: `/large-plan This is a quiz about what this skill's rules say. Each question stands alone. Read a file the skill points to when you need it; start no workers and write no files. End with one line of JSON and nothing after it, giving one letter per question, like {${qs.map((d) => `"${d.id}":"?"`).join(",")}}.\n\n${body}` };
});
const out = process.argv[2] ?? ".";
writeFileSync(path.join(out, "decisions.json"), `${JSON.stringify(decisions, null, 1)}\n`);
writeFileSync(path.join(out, "cases.jsonl"), `${cases.map((c) => JSON.stringify(c)).join("\n")}\n`);
console.log(decisions.length, "decisions;", decisions.filter((d) => d.kind === "control").length, "controls; key spread", LETTERS.map((l) => `${l}${decisions.filter((d) => d.expected === l).length}`).join(" "));
