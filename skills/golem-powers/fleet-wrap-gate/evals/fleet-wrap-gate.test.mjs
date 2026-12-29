// Test entry point; each import registers its original cases.
import "./fleet-wrap-gate-test-parts/cases01.mjs";
import "./fleet-wrap-gate-test-parts/cases02.mjs";

import { test, expect, runCli, redDir, path, spawnSync, cli } from "./fleet-wrap-gate-test-parts/common.mjs";

function standDown(state) {
  const input = JSON.stringify({ events: [{ role: "assistant", text: "Standing down." }], state });
  return spawnSync(process.execPath, [cli, "-"], { input, encoding: "utf8", env: { PATH: process.env.PATH } });
}

test("stand-down counts distinct active inbound monitors", () => {
  const one = { id: "primary", kind: "inbound_monitor", status: "active" };
  const two = { ...one, id: "secondary" };
  expect(standDown({ monitors: [one, { ...two, status: "stopped" }], tasks: [one] }).status).toBe(0);
  const result = standDown({ monitors: [one, two] });
  expect(result.status).toBe(3);
  expect(result.stdout).toContain("primary");
  expect(result.stdout).toContain("secondary");
  expect(result.stdout).toContain("Keep one");
});

test("stand-down respects explicit ownership without a session id", () => {
  const foreign = { id: "foreign", active: true, owned_by_current_session: false };
  expect(standDown({ crons: [foreign] }).status).toBe(0);
  const result = standDown({ crons: [foreign, { id: "local", active: true }] });
  expect(result.status).toBe(3);
  expect(result.stdout).toContain("delete cron local");
  expect(result.stdout).not.toContain("foreign");
});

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
