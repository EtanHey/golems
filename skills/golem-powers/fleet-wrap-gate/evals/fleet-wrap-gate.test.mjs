// Test entry point; each import registers its original cases.
import "./fleet-wrap-gate-test-parts/cases01.mjs";
import "./fleet-wrap-gate-test-parts/cases02.mjs";

import { test, expect, runCli, redDir, path } from "./fleet-wrap-gate-test-parts/common.mjs";

test("CLI requires identification for an unknown loop and never targets a foreign task", () => {
  const result = runCli(path.join(redDir, "25-forgotten-sleep-poll-after-done.json"));
  expect(result.status).toBe(3);
  expect(result.stdout).toContain("FLEETWRAP_LOOP_ALIVE");
  expect(result.stdout).toContain("Identify");
  expect(result.stdout).toContain("verify current-session ownership; only then use TaskStop with that verified id");
  expect(result.stdout).not.toContain("unknown-loop");
  expect(result.stdout).not.toContain("foreign-loop-25");
});

test("CLI retains exact cleanup for a real owned loop and cron", () => {
  for (const [fixture, command] of [
    ["19-etan-decision-loop-state.json", "TaskStop loop-etan-19"],
    ["18-wrapped-live-cron-state.json", "delete cron cron-health-18"],
  ]) {
    const result = runCli(path.join(redDir, fixture));
    expect(result.status).toBe(3);
    expect(result.stdout).toContain(command);
  }
});
