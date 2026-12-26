import { afterEach, expect, setDefaultTimeout, test } from "bun:test";
import { spawnSync } from "node:child_process";
import { readFileSync, rmSync, writeFileSync } from "node:fs";
import path from "node:path";
import { callHook, closedCommand, closedFixture, dirs, git, run } from "./install-hooks-fixtures.mjs";

// Every test builds a git fixture and spawns node; a cold CI runner needs headroom.
setDefaultTimeout(30_000);
afterEach(() => dirs.splice(0).forEach((d) => rmSync(d, { recursive: true, force: true })));

test("R1 F2: a hanging fail-closed gate denies (exit 2, static) before its 5 s harness timeout and its process group is killed", () => {
  const fx = closedFixture();
  const hook = path.join(fx.repo, "skills/golem-powers/demo-gate/hooks/demo-gate.py");
  const pidFile = path.join(fx.root, "grandchild.pid");
  writeFileSync(hook, "import subprocess, sys, time\nsys.stdin.read()\n" +
    `p = subprocess.Popen(['sleep', '30'])\nopen(${JSON.stringify(pidFile)}, 'w').write(str(p.pid))\nprint('{"partial": ')\ntime.sleep(30)\n`);
  git(fx.repo, "add", "."); git(fx.repo, "commit", "-qm", "hanging gate"); git(fx.repo, "push", "-q", "origin", "HEAD:master");
  expect(run(fx, "--apply").status).toBe(0);
  const started = Date.now();
  const r = callHook(fx, closedCommand(fx));
  const elapsed = Date.now() - started;
  const slow = "Blocked: a golems safety check took too long and was stopped (often a busy machine). Retry the command in a minute.";
  expect([r.status, JSON.parse(r.stdout)]).toEqual([2, { decision: "block", reason: slow, hookSpecificOutput: {
    hookEventName: "PreToolUse", permissionDecision: "deny", permissionDecisionReason: slow } }]);
  expect(elapsed).toBeGreaterThan(3_500);
  expect(elapsed).toBeLessThan(5_000);
  const grandchild = Number(readFileSync(pidFile, "utf8"));
  expect(spawnSync("kill", ["-0", String(grandchild)]).status).not.toBe(0);  // the hook's own child is gone too
});
