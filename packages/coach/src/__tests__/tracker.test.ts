import { testBun } from "@golems/shared/test-bun";
import { describe, test, expect, beforeAll } from "bun:test";
import { mkdtempSync, rmSync, existsSync } from "fs";
import { tmpdir } from "os";
import { join } from "path";
import { getWeeklySummary, formatWeeklySummary } from "../tracker";

// Use a temp directory for tests
const homePrefix = join(tmpdir(), "coach-summary-");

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
