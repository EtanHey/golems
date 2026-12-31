import { testBun } from "@golems/shared/test-bun";
import { describe, expect, it } from "bun:test";
import { join } from "node:path";

// Isolate the worker's module mocks, clock, and startup side effects.
function runWorker(start: string, tick: string) {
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
      async getTodayEvents() {}, async getEcosystemStatus() {},
      generateDailyPlan() {}, formatPlanText() {}
    }));
    Bun.serve = () => ({});
    const timers = new Map();
    globalThis.setInterval = (fn, ms) => timers.set(ms, fn);
    setSystemTime(new Date("${start}"));
    await import(${JSON.stringify(worker)});
    setSystemTime(new Date("${tick}"));
    timers.get(600000)();
  `;
  const child = Bun.spawnSync([...testBun, "--eval", script], {
    env: { PATH: process.env.PATH, TMPDIR: process.env.TMPDIR },
  });
  expect(child.exitCode, child.stderr.toString()).toBe(0);
  return child.stdout.toString().split("\n").filter(line => line.startsWith("MAIL "));
}

describe("Israel email schedule", () => {
  it("skips lunch on startup and resumes at 13:00", () => {
    expect(runWorker("2026-12-31T10:50Z", "2026-12-31T11:00Z"))
      .toEqual(["MAIL 2026-12-31T11:00:00.000Z"]);
  });

  it("runs once across startup and a tick at 22:00 in summer", () => {
    expect(runWorker("2026-07-01T19:00Z", "2026-07-01T19:10Z"))
      .toEqual(["MAIL 2026-07-01T19:00:00.000Z"]);
  });

  it("runs once across startup and a tick at 06:00 in winter", () => {
    expect(runWorker("2026-12-31T04:00Z", "2026-12-31T04:10Z"))
      .toEqual(["MAIL 2026-12-31T04:00:00.000Z"]);
  });
});
