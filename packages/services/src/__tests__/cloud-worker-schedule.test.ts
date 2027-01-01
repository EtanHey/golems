import { testBun } from "@golems/shared/test-bun";
import { describe, expect, it } from "bun:test";
import { join } from "node:path";

// Isolate the worker's module mocks, clock, and startup side effects.
function runWorker(start: string, tick: string, failPlan = false) {
  const worker = join(import.meta.dir, "../cloud-worker.ts");
  const script = `
    import { mock, setSystemTime } from "bun:test";
    mock.module("@golems/shared/lib/load-env", () => ({}));
    mock.module("@golems/shared/lib/process-guards", () => ({ installProcessGuards() {} }));
    mock.module("@golems/shared/lib/axiom", () => ({ logServiceEvent() {}, logError() {} }));
    mock.module("@golems/shared/email/index", () => ({
      async processEmails() { console.log("MAIL", new Date().toISOString()); }
    }));
    mock.module("@golems/coach/index", () => ({
      async getTodayEvents() { throw new Error("calendar unavailable"); },
      async getEcosystemStatus() {},
      generateDailyPlan(events) {
        if (${failPlan}) throw new Error("fixture plan error");
        return events === null ? "missing calendar" : "unexpected";
      },
      formatPlanText(plan) { return plan; }
    }));
    Bun.serve = () => ({});
    const timers = new Map();
    globalThis.setInterval = (fn, ms) => timers.set(ms, fn);
    setSystemTime(new Date("${start}"));
    await import(${JSON.stringify(worker)});
    timers.get(60000)();
    await Bun.sleep(0);
    setSystemTime(new Date("${tick}"));
    timers.get(600000)();
  `;
  const child = Bun.spawnSync([...testBun, "--eval", script], {
    env: { PATH: process.env.PATH, TMPDIR: process.env.TMPDIR },
  });
  expect(child.exitCode, child.stderr.toString()).toBe(0);
  return { stdout: child.stdout.toString(), stderr: child.stderr.toString() };
}

function mailRuns(start: string, tick: string) {
  return runWorker(start, tick).stdout.split("\n").filter(line => line.startsWith("MAIL "));
}

describe("Israel email schedule", () => {
  it("skips lunch on startup and resumes at 13:00", () => {
    expect(mailRuns("2026-12-31T10:50Z", "2026-12-31T11:00Z"))
      .toEqual(["MAIL 2026-12-31T11:00:00.000Z"]);
  });

  it("runs once across startup and a tick at 22:00 in summer", () => {
    expect(mailRuns("2026-07-01T19:00Z", "2026-07-01T19:10Z"))
      .toEqual(["MAIL 2026-07-01T19:00:00.000Z"]);
  });

  it("runs once across startup and a tick at 06:00 in winter", () => {
    expect(mailRuns("2026-12-31T04:00Z", "2026-12-31T04:10Z"))
      .toEqual(["MAIL 2026-12-31T04:00:00.000Z"]);
  });
});

it("prints the partial briefing and reports plan failure once before later mail", () => {
  const { stdout, stderr } = runWorker("2026-12-31T06:00Z", "2026-12-31T07:00Z", true);
  expect(stdout).toContain("*Morning Briefing*");
  expect(stderr).toContain("Briefing FAILED");
  expect(stderr).toContain("Could not generate daily plan: fixture plan error");
  expect((stdout + stderr).match(/fixture plan error/g)).toHaveLength(1);
  expect(stdout).not.toContain("Briefing completed");
  expect(stdout).toContain("MAIL 2026-12-31T07:00:00.000Z");
});

it("still prints a plan when only the calendar is unavailable", () => {
  const { stdout } = runWorker("2026-12-31T06:00Z", "2026-12-31T07:00Z");
  expect(stdout).toContain("*Daily Plan*\nmissing calendar");
  expect(stdout).toContain("Briefing completed");
});
