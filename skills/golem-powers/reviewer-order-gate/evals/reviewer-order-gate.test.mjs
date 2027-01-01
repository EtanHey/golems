// Fixture replay for reviewer-order-gate: every fixture is fed to the real hook
// wrapper on stdin, with `gh` stubbed on PATH. No network: the stub serves a
// canned `gh pr view --json` response per PR number, hangs, or is absent.
//
// Behavioural baseline: when the hook file is absent (master before this gate,
// or REVIEWER_ORDER_GATE_HOOK pointing nowhere), a reviewer spawn meets no
// PreToolUse hook and is allowed ungated. The harness then reports `{}` for
// every fixture, so each DENY/ADVISORY fixture fails at assertion level.

import { test, expect } from "bun:test";
import { chmodSync, mkdirSync, mkdtempSync, readdirSync, readFileSync, rmSync, writeFileSync, existsSync } from "node:fs";
import { spawnSync } from "node:child_process";
import { tmpdir } from "node:os";
import { fileURLToPath } from "node:url";
import path from "node:path";

const here = path.dirname(fileURLToPath(import.meta.url));
const HOOK = process.env.REVIEWER_ORDER_GATE_HOOK ?? path.join(here, "..", "scripts", "reviewer-order-gate-hook.mjs");
const SRC = path.join(here, "..", "src", "reviewer-order-gate.mjs");
const gate = existsSync(SRC) ? await import(SRC) : null;
const NODE = Bun.which("node") ?? "node";
const DENY_PREFIX = "REVIEWER-ORDER-GATE: implementer not done —";

const fixtures = readdirSync(path.join(here, "fixtures"))
  .filter((f) => f.endsWith(".json"))
  .sort()
  .map((f) => ({ file: f, ...JSON.parse(readFileSync(path.join(here, "fixtures", f), "utf8")) }));

function sub(value, dir) {
  return JSON.parse(JSON.stringify(value).replaceAll("{{DIR}}", dir));
}

function writeStub(bin, body) {
  const gh = path.join(bin, "gh");
  writeFileSync(gh, `#!/bin/sh\n${body}\n`);
  chmodSync(gh, 0o755);
}

// Returns { stdout, log, elapsedMs } for one hook run.
function runHook({ payload, files = {}, gh, env = {}, lookup_slack_ms, slow = false }, stdinOverride) {
  const dir = mkdtempSync(path.join(tmpdir(), "reviewer-order-gate-"));
  try {
    for (const [rel, content] of Object.entries(files)) {
      const p = path.join(dir, rel);
      mkdirSync(path.dirname(p), { recursive: true });
      writeFileSync(p, content.replaceAll("{{DIR}}", dir));
    }
    const bin = path.join(dir, "bin");
    mkdirSync(bin);
    const log = path.join(dir, "gh.log");
    let PATH = `${bin}:/usr/bin:/bin`;
    if (gh === "missing") {
      PATH = bin;
    } else if (gh === "hang") {
      writeStub(bin, `printf '%s\\n' "$*" >> '${log}'\nexec sleep 5`);
    } else if (typeof gh === "string") {
      writeStub(bin, `printf '%s\\n' "$*" >> '${log}'\n${gh}`);
    } else if (gh) {
      // One canned response per PR number (gh.prs), with gh.pr as the default.
      const prs = { ...(gh.pr ? { default: { ...gh.pr, head_age_minutes: gh.head_age_minutes } } : {}), ...(gh.prs ?? {}) };
      for (const [n, { head_age_minutes, ...pr }] of Object.entries(prs)) {
        // Per-PR failure modes: {"bad-json": true} serves garbage, {"hang": true} ignores SIGTERM and
        // sleeps, {"raw": <json>} serves that JSON verbatim (malformed shapes).
        if ("raw" in pr) {
          writeFileSync(path.join(dir, `resp-${n}.json`), JSON.stringify(pr.raw));
          continue;
        }
        if (pr["bad-json"] || pr.hang) {
          writeFileSync(path.join(dir, `resp-${n}.json`), pr.hang ? "" : "not json{");
          if (pr.hang) writeFileSync(path.join(dir, `resp-${n}.hang`), "");
          continue;
        }
        const committedDate = new Date(Date.now() - head_age_minutes * 60_000).toISOString();
        writeFileSync(path.join(dir, `resp-${n}.json`), JSON.stringify({ ...pr, commits: [{ oid: "older", committedDate: "2020-01-01T00:00:00Z" }, { oid: pr.headRefOid, committedDate }] }));
      }
      writeStub(bin, [
        `printf '%s\\n' "$*" >> '${log}'`,
        `n=$(printf '%s' "$3" | sed 's#.*/##')`,
        `f='${dir}/resp-'"$n"'.json'`,
        `[ -f "$f" ] || f='${dir}/resp-default.json'`,
        `if [ -f '${dir}/resp-'"$n"'.hang' ]; then trap '' TERM; exec sleep 10; fi`,
        slow ? "sleep 0.4" : "",
        `cat "$f"`,
      ].join("\n"));
    } else {
      writeStub(bin, `printf '%s\\n' "$*" >> '${log}'\necho 'stub: unexpected gh call' >&2\nexit 1`);
    }
    if (!existsSync(HOOK)) return { stdout: {}, log: "", elapsedMs: 0 }; // ungated baseline
    if (lookup_slack_ms != null) {
      // A frozen evaluate() clock cannot stop spawnSync's real timeout. Time
      // the ordinary first answer and reserve that cost for each lookup.
      const refs = gate.extractPrRefs(payload.tool_input.task);
      const start = performance.now();
      const probe = spawnSync("gh", ["pr", "view", ...refs[0].args], { env: { PATH, HOME: dir }, timeout: 1500 });
      const cost = Math.ceil(performance.now() - start);
      expect(probe.status).toBe(0);
      writeFileSync(log, "");
      env = { ...env, REVIEWER_ORDER_GATE_GH_BUDGET_MS: String(cost * refs.length + lookup_slack_ms) };
    }
    const started = performance.now();
    const proc = spawnSync(NODE, [HOOK], {
      input: stdinOverride ?? JSON.stringify(sub(payload, dir)),
      encoding: "utf8",
      env: { PATH, HOME: dir, ...env },
      timeout: 8000,
    });
    const elapsedMs = performance.now() - started;
    expect(proc.status).toBe(0);
    return {
      stdout: JSON.parse(proc.stdout || "{}"),
      log: existsSync(log) ? readFileSync(log, "utf8") : "",
      elapsedMs,
    };
  } finally {
    rmSync(dir, { recursive: true, force: true });
  }
}

test("fixture coverage: every brief-required specimen is present", () => {
  const specimens = fixtures.map((fx) => fx.specimen);
  for (const s of [
    "review-without-pr-is-untouched",
    "reviewer-citing-report-whose-last-line-is-done-is-allowed",
    "report-whose-done-marker-is-not-the-last-line-is-denied",
    "reviewer-citing-pr-with-pending-checks-is-denied",
    "reviewer-citing-pr-with-finished-checks-is-allowed",
    "cloud-branch-pr-whose-head-is-under-ten-minutes-old-is-denied",
    "cloud-branch-pr-with-stable-head-and-finished-checks-is-allowed",
    "implementor-spawn-is-untouched",
    "gh-missing-fails-open-with-advisory",
    "gh-timeout-fails-open-with-advisory",
    "finished-pr-warns-on-pending-context-first",
    "finished-pr-warns-on-pending-target-first",
    "done-report-warns-on-a-cited-pr-with-running-checks",
    "gh-that-ignores-sigterm-is-still-bounded-and-fails-open",
    "role-matching-is-exact-review-only",
    "merged-cited-pr-with-pending-checks-warns",
    "closed-cited-pr-with-pending-checks-warns",
    "observed-pending-warns-on-later-bad-json-lookup",
    "observed-pending-warns-on-later-hang-lookup",
    "observed-pending-warns-on-earlier-bad-json-lookup",
    "observed-pending-warns-on-later-object-rollup",
    "observed-pending-warns-on-later-null-check-in-rollup",
    "malformed-rollup-alone-fails-open",
  ]) expect(specimens).toContain(s);
});

for (const fx of fixtures) {
  test(`${fx.file}: ${fx.specimen} → ${fx.expect}`, () => {
    const { stdout, log, elapsedMs } = runHook(fx);
    expect(elapsedMs).toBeLessThan(fx.max_elapsed_ms ?? 5000);
    const hso = stdout.hookSpecificOutput;
    if (fx.expect === "ALLOW" || fx.expect === "UNTOUCHED") {
      expect(stdout).toEqual({});
    } else if (fx.expect === "DENY") {
      expect(hso?.hookEventName).toBe("PreToolUse");
      expect(hso?.permissionDecision).toBe("deny");
      expect(hso?.permissionDecisionReason.startsWith(DENY_PREFIX)).toBe(true);
      expect(hso?.permissionDecisionReason).not.toContain("\n");
      expect(hso?.permissionDecisionReason).toContain(fx.reason_contains);
    } else if (fx.expect === "ADVISORY") {
      expect(hso?.permissionDecision).toBeUndefined();
      expect(hso?.additionalContext).toContain("REVIEWER-ORDER-GATE advisory");
      expect(hso?.additionalContext).toContain(fx.reason_contains);
      if (fx.lookup_slack_ms != null) expect(hso.additionalContext).toContain("gh pr view 2 ");
    } else {
      throw new Error(`unknown expect ${fx.expect}`);
    }
    if (fx.expect === "UNTOUCHED") expect(log).toBe("");
    if (fx.expect_gh_args) expect(log.split("\n")[0].startsWith(fx.expect_gh_args.join(" "))).toBe(true);
  });
}

for (const [file, reason] of [["23-", "returned non-JSON output"], ["24-", "timed out"]]) {
  test(`slow gh: PR 2 ${reason} after pending PR 1`, () => {
    const fx = fixtures.find((fixture) => fixture.file.startsWith(file));
    const { stdout, log } = runHook({ ...fx, slow: true });
    expect(stdout.hookSpecificOutput?.additionalContext).toContain(`gh pr view 2 ${reason}`);
    expect(log.trim().split("\n").map((line) => line.split(" ")[2])).toEqual(["1", "2"]);
  });
}

const reviewerPr = {
  hook_event_name: "PreToolUse",
  tool_name: "mcp__t3_code__delegate_task",
  tool_input: { role: "review", task: "Review example/widget#293." },
};

const t3Delegates = ["t3_code", "t3-code", "t3_code_direct", "t3-code-direct", "t3code"]
  .map((server) => `mcp__${server}__delegate_task`);
const unrelatedDelegate = "mcp__other__delegate_task";

for (const tool_name of [...t3Delegates, unrelatedDelegate]) {
  test(`T3 alias ${tool_name}: pending draft without a report`, () => {
    const url = "https://github.com/example/widget/pull/7";
    const run = (role) => runHook({
      payload: { hook_event_name: "PreToolUse", tool_name, tool_input: { role, task: `Review ${url}` } },
      gh: { pr: { state: "OPEN", isDraft: true, headRefName: "feature", headRefOid: "abc123",
        statusCheckRollup: [{ name: "tests", status: "IN_PROGRESS" }] }, head_age_minutes: 20 },
    });
    const { stdout, log } = run("review");
    if (tool_name === unrelatedDelegate) {
      expect(stdout).toEqual({});
      expect(log).toBe("");
    } else {
      expect(stdout.hookSpecificOutput?.permissionDecision).toBe("deny");
      expect(stdout.hookSpecificOutput.permissionDecisionReason).toContain("checks still running");
      expect(log).toContain(`pr view ${url}`);
    }
    const implementation = run("implementation");
    expect(implementation.stdout).toEqual({});
    expect(implementation.log).toBe("");
  });
}

for (const tool_name of ["mcp__t3_code__delegate_task", "mcp__t3-code__delegate_task"]) {
  const payload = (task, role = "review") => ({
    hook_event_name: "PreToolUse", tool_name, tool_input: { role, task },
  });

  test(`T3 ${tool_name}: missing implementer evidence denies review`, () => {
    const { stdout } = runHook({ payload: payload("Review https://github.com/EtanHey/golems/pull/293."),
      gh: { pr: { state: "OPEN", headRefName: "feature", headRefOid: "abc123", statusCheckRollup: [] }, head_age_minutes: 20 } });
    expect(stdout.hookSpecificOutput?.permissionDecision).toBe("deny");
    expect(stdout.hookSpecificOutput?.permissionDecisionReason).toContain("no implementer report");
  });

  test(`T3 ${tool_name}: task report evidence is evaluated`, () => {
    for (const [report, denied] of [["finished\nDONE_WORKER\n", false], ["DONE_WORKER\nstill editing\n", true]]) {
      const { stdout } = runHook({
        payload: payload("Review https://github.com/EtanHey/golems/pull/293 per {{DIR}}/report.md"), files: { "report.md": report },
        gh: "echo 'not found' >&2; exit 1",
      });
      if (denied) expect(stdout.hookSpecificOutput?.permissionDecision).toBe("deny");
      else expect(stdout).toEqual({});
    }
  });

  test(`T3 ${tool_name}: task follows a file-backed brief`, () => {
    for (const [report, denied] of [["ok\nDONE_WORKER\n", false], ["still editing\n", true]]) {
      const { stdout } = runHook({
        payload: payload("Read and follow {{DIR}}/brief.md"),
        files: { "brief.md": "Review https://github.com/EtanHey/golems/pull/293 per {{DIR}}/report.md", "report.md": report },
        gh: "echo 'not found' >&2; exit 1",
      });
      if (denied) expect(stdout.hookSpecificOutput?.permissionDecision).toBe("deny");
      else expect(stdout).toEqual({});
    }
  });

  test(`T3 ${tool_name}: non-task fields cannot supply evidence for task`, () => {
    const input = payload("Review https://github.com/EtanHey/golems/pull/293.");
    input.tool_input.prompt = "Review per {{DIR}}/report.md";
    input.tool_input.boot_prompt_path = "{{DIR}}/report.md";
    const { stdout } = runHook({ payload: input, files: { "report.md": "ok\nDONE_WORKER\n" }, gh: "echo 'not found' >&2; exit 1" });
    expect(stdout.hookSpecificOutput?.permissionDecision).toBe("deny");
  });

  test(`T3 ${tool_name}: r1 pending CI with DONE warns and allows`, () => {
    const { stdout, log } = runHook({
      payload: payload("Review #293 per {{DIR}}/report.md"),
      files: { "report.md": "ok\nDONE_WORKER\n" },
      gh: { pr: { state: "OPEN", headRefName: "feature", headRefOid: "abc123", statusCheckRollup: [{ name: "tests", status: "IN_PROGRESS" }] }, head_age_minutes: 20 },
    });
    expect(stdout.hookSpecificOutput?.permissionDecision).toBeUndefined();
    expect(stdout.hookSpecificOutput?.additionalContext).toContain("checks still running");
    expect(log).toContain("pr view 293");
  });

  test(`T3 ${tool_name}: r1 cross-repo bare PR lookup warns and allows`, () => {
    for (const gh of [
      "echo 'GraphQL: Could not resolve to a PullRequest with the number of 211.' >&2; exit 1",
      { pr: { state: "MERGED", headRefName: "feature", headRefOid: "abc123", statusCheckRollup: [{ name: "tests", status: "IN_PROGRESS" }] }, head_age_minutes: 20 },
      { pr: { state: "CLOSED", headRefName: "feature", headRefOid: "abc123", statusCheckRollup: [] }, head_age_minutes: 20 },
    ]) {
      const input = payload("Review golems #211.");
      input.cwd = "{{DIR}}/lead-repo";
      const { stdout } = runHook({ payload: input, files: { "lead-repo/README.md": "lead repo" }, gh });
      expect(stdout.hookSpecificOutput?.permissionDecision).toBeUndefined();
      expect(stdout.hookSpecificOutput?.additionalContext).toContain("#211");
    }
  });

  test(`T3 ${tool_name}: r1 plan evaluator without PR stays untouched`, () => {
    for (const task of [
      "Review the plan at {{DIR}}/plan.md and score it 0-10.",
      "You are an adversarial evaluator.\nPLAN: {{DIR}}/plan.md\nPRODUCING AGENT'S OUTPUT: {{DIR}}/report.md\nPASS CRITERIA: tests pass",
      "Read and follow {{DIR}}/brief.md",
    ]) {
      const { stdout, log } = runHook({ payload: payload(task), files: {
        "plan.md": "# Plan\nPhase 1 ...", "report.md": "Work finished, files at x.\nTASK_DONE\n",
        "brief.md": "Review the plan at {{DIR}}/plan.md",
      } });
      expect(stdout).toEqual({});
      expect(log).toBe("");
    }
  });

  test(`T3 ${tool_name}: r1 fleet DONE markers allow pending PR review`, () => {
    for (const marker of ["DONE_WORKER", "TASK_DONE", "DONE", "DONE: finished", "### worker -> @lead - 2026-12-13 DONE: finished"]) {
      const { stdout } = runHook({ payload: payload("Review https://github.com/EtanHey/golems/pull/293 per {{DIR}}/report.md"),
        files: { "report.md": `finished\n${marker}\n` },
        gh: { pr: { state: "OPEN", headRefName: "feature", headRefOid: "abc123", statusCheckRollup: [] }, head_age_minutes: 20 },
      });
      expect(stdout.hookSpecificOutput?.permissionDecision).toBeUndefined();
      expect(stdout.hookSpecificOutput?.additionalContext).toContain("no checks reported");
    }
  });

  test(`T3 ${tool_name}: r1 open pending PR without implementer DONE still denies`, () => {
    for (const report of ["still editing", "TASK_DONE\nstill editing", "NOT_DONE: editing"]) {
      const { stdout } = runHook({ payload: payload("Review https://github.com/EtanHey/golems/pull/293 per {{DIR}}/report.md"),
        files: { "report.md": report },
        gh: { pr: { state: "OPEN", headRefName: "feature", headRefOid: "abc123", statusCheckRollup: [{ name: "tests", status: "IN_PROGRESS" }] }, head_age_minutes: 20 },
      });
      expect(stdout.hookSpecificOutput?.permissionDecision).toBe("deny");
    }
  });

  test(`T3 ${tool_name}: r1 full URL not found retains evidence denial`, () => {
    const { stdout } = runHook({ payload: payload("Review https://github.com/EtanHey/golems/pull/211"),
      gh: "echo 'not found' >&2; exit 1" });
    expect(stdout.hookSpecificOutput?.permissionDecision).toBe("deny");
  });

  test(`T3 ${tool_name}: unrelated roles stay untouched`, () => {
    for (const role of ["research", "implementation", "general", "reviewer", undefined]) {
      const input = payload("Review #293", role);
      if (role === undefined) delete input.tool_input.role;
      const { stdout, log } = runHook({ payload: input });
      expect(stdout).toEqual({});
      expect(log).toBe("");
    }
  });
}

test("T3 reviewer-order manifest matchers include delegate_task on both hosts", () => {
  const manifest = JSON.parse(readFileSync(path.join(here, "../../../../scripts/hooks/manifest.json"), "utf8"));
  for (const host of ["mbp", "client"]) {
    const entry = manifest.hosts[host].find((hook) => hook.id === "reviewer-order-gate");
    const matcher = new RegExp(`^(?:${entry.matcher})$`);
    expect(entry.event).toBe("PreToolUse");
    for (const tool of t3Delegates) {
      expect(matcher.test(tool)).toBe(true);
    }
    expect(matcher.test("mcp__t3_code__t3_thread_read")).toBe(false);
    expect(matcher.test(unrelatedDelegate)).toBe(false);
  }
});

test("gh returning garbage (gate crash) fails open with an advisory", () => {
  const { stdout } = runHook({ payload: reviewerPr, gh: "echo 'not json{'" });
  expect(stdout.hookSpecificOutput?.permissionDecision).toBeUndefined();
  expect(stdout.hookSpecificOutput?.additionalContext).toContain("REVIEWER-ORDER-GATE advisory");
});

test("gh auth failure fails open; only a not-found PR counts as missing evidence", () => {
  const auth = runHook({ payload: reviewerPr, gh: "echo 'gh auth login required' >&2; exit 4" });
  expect(auth.stdout.hookSpecificOutput?.additionalContext).toContain("REVIEWER-ORDER-GATE advisory");
  const notFound = runHook({ payload: reviewerPr, gh: "echo 'GraphQL: Could not resolve to a PullRequest with the number of 293.' >&2; exit 1" });
  expect(notFound.stdout.hookSpecificOutput?.permissionDecision).toBe("deny");
});

test("malformed stdin fails open with an advisory", () => {
  const { stdout } = runHook({ payload: {} }, "{not json");
  expect(stdout.hookSpecificOutput?.permissionDecision).toBeUndefined();
  expect(stdout.hookSpecificOutput?.additionalContext).toContain("REVIEWER-ORDER-GATE advisory");
});

test("unreadable file-backed task fails open with an advisory", () => {
  const { stdout } = runHook({
    payload: { ...reviewerPr, tool_input: { role: "review", task: "Read and follow {{DIR}}/nope.md" } },
  });
  expect(stdout.hookSpecificOutput?.additionalContext).toContain("REVIEWER-ORDER-GATE advisory");
});

test("gh budget from the environment is clamped under the 5 s manifest timeout", () => {
  const { stdout, elapsedMs } = runHook({
    payload: reviewerPr,
    gh: "trap '' TERM; exec sleep 10",
    env: { REVIEWER_ORDER_GATE_GH_BUDGET_MS: "999999" },
  });
  expect(stdout.hookSpecificOutput?.additionalContext).toContain("timed out");
  expect(elapsedMs).toBeLessThan(4500);
});

test("a report whose tail read starts mid-line is not taken as DONE", () => {
  // The only line is NOT_DONE_WORKER + padding; a naive 256 KiB tail starts at "DONE_WORKER".
  const body = "NOT_DONE_WORKER" + " ".repeat(262144 - "DONE_WORKER".length);
  const { stdout } = runHook({
    payload: { ...reviewerPr, tool_input: { role: "review", task: "Review example/widget#7 per {{DIR}}/impl/report.md" } },
    gh: "echo not found >&2; exit 1",
    files: { "impl/report.md": body },
  });
  expect(stdout.hookSpecificOutput?.permissionDecision).toBe("deny");
});

test("a long file-backed task keeps the report path at its start", () => {
  const { stdout } = runHook({
    payload: { ...reviewerPr, tool_input: { role: "review", task: "Read and follow {{DIR}}/brief.md" } },
    gh: "echo not found >&2; exit 1",
    files: { "impl/report.md": "ok\nDONE_WORKER\n", "brief.md": `Review example/widget#7. Report: {{DIR}}/impl/report.md\n${"x".repeat(300_000)}\n` },
  });
  expect(stdout).toEqual({});
});

test("a file-backed task over the brief cap fails open instead of claiming no evidence", () => {
  const { stdout } = runHook({
    payload: { ...reviewerPr, tool_input: { role: "review", task: "Read and follow {{DIR}}/brief.md" } },
    files: { "brief.md": `Report: nowhere\n${"x".repeat(1_100_000)}\n` },
  });
  expect(stdout.hookSpecificOutput?.permissionDecision).toBeUndefined();
  expect(stdout.hookSpecificOutput?.additionalContext).toContain("REVIEWER-ORDER-GATE advisory");
});

test("lastNonEmptyLine ignores trailing blank lines and CRLF", () => {
  expect(gate).not.toBeNull();
  expect(gate.lastNonEmptyLine("a\r\nDONE_X\r\n\r\n  \n")).toBe("DONE_X");
  expect(gate.lastNonEmptyLine("")).toBe("");
});

test("extractPrRefs finds URLs, owner/repo#N and bare #N once each", () => {
  expect(gate).not.toBeNull();
  const refs = gate.extractPrRefs("See https://github.com/EtanHey/golems/pull/12 and example/widget#7, then #12 and (#9).");
  expect(refs).toEqual([
    { label: "https://github.com/EtanHey/golems/pull/12", args: ["https://github.com/EtanHey/golems/pull/12"] },
    { label: "example/widget#7", args: ["7", "--repo", "example/widget"] },
    { label: "#12", args: ["12"] },
    { label: "#9", args: ["9"] },
  ]);
});

test("classifyChecks: CheckRun status and StatusContext state both count", () => {
  expect(gate).not.toBeNull();
  expect(gate.classifyChecks([])).toEqual({ total: 0, pending: [] });
  expect(gate.classifyChecks([
    { __typename: "CheckRun", name: "a", status: "QUEUED" },
    { __typename: "CheckRun", name: "b", status: "COMPLETED", conclusion: "FAILURE" },
    { __typename: "StatusContext", context: "c", state: "EXPECTED" },
    { __typename: "StatusContext", context: "d", state: "ERROR" },
  ])).toEqual({ total: 4, pending: ["a", "c"] });
});
