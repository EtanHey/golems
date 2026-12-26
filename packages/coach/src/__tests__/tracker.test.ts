import { testBun } from "@golems/shared/test-bun";
import { describe, test, expect, beforeAll } from "bun:test";
import { mkdtempSync, rmSync, existsSync } from "fs";
import { tmpdir } from "os";
import { join } from "path";
import { recordDay, getWeeklySummary, formatWeeklySummary } from "../tracker";
import type { DailyPlan } from "../schedule-engine";

// Use a temp directory for tests
const homePrefix = join(tmpdir(), "coach-summary-");

function makePlan(overrides: Partial<DailyPlan> = {}): DailyPlan {
  return {
    date: "2026-02-11",
    greeting: "Good morning",
    blocks: [
      {
        start: "09:00",
        end: "09:30",
        type: "meeting",
        title: "Standup",
        source: "calendar",
      },
      {
        start: "14:00",
        end: "15:00",
        type: "meeting",
        title: "1:1",
        source: "calendar",
      },
    ],
    pendingItems: ["[HIGH] 2 overdue follow-ups", "[MEDIUM] 3 job matches"],
    summary: "Today: 2 meetings, 1 urgent item",
    ...overrides,
  };
}

describe("Tracker", () => {
  let summary: ReturnType<typeof getWeeklySummary>;
  let message: ReturnType<typeof formatWeeklySummary>;
  let wroteCache: boolean;

  beforeAll(() => {
    // The tracker captures HOME on import. Load it only in the isolated child.
    const home = mkdtempSync(homePrefix);
    try {
      const child = Bun.spawnSync([
        ...testBun,
        "--preload", join(import.meta.dir, "../schedule-engine.ts"),
        "--eval", `
          import { getWeeklySummary, formatWeeklySummary } from "./tracker";
          console.log(JSON.stringify([getWeeklySummary(), formatWeeklySummary()]));
        `,
      ], {
        cwd: join(import.meta.dir, ".."),
        env: { PATH: process.env.PATH, HOME: home, BUN_RUNTIME_TRANSPILER_CACHE_PATH: "0" },
      });
      expect(child.exitCode, child.stderr.toString()).toBe(0);
      [summary, message] = JSON.parse(child.stdout.toString());
      wroteCache = existsSync(join(home, "Library/Caches/bun"));
    } finally {
      rmSync(home, { recursive: true });
    }
  });

  test("child tracker run leaves no Bun cache in the repo", () => {
    expect(wroteCache).toBe(false);
    expect(existsSync(join(import.meta.dir, "../../Library/Caches/bun"))).toBe(false);
  });

  test("returns empty summary when no data", () => {
    expect(summary.days).toBe(0);
    expect(summary.completionRate).toBe("N/A");
  });

  test("formats summary text", () => {
    expect(message).toContain("Weekly Summary");
    expect(message).toContain("Days tracked: 0/7");
    expect(message).toContain("Task completion: N/A");
  });
});
