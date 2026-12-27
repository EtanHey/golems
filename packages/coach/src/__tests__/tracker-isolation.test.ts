import { testBun } from "@golems/shared/test-bun";
import { expect, test } from "bun:test";
import { mkdtempSync, rmSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";

test("summary tests ignore records in the invoking home", () => {
  const home = mkdtempSync(join(tmpdir(), "coach-records-"));
  const env = {
    PATH: process.env.PATH,
    HOME: home,
    TMPDIR: home,
    BUN_RUNTIME_TRANSPILER_CACHE_PATH: "0",
  };
  try {
    const seed = Bun.spawnSync([...testBun, "--eval", `
      import { recordDay, getWeeklySummary } from "./tracker";
      recordDay({ date: new Date().toISOString(), blocks: [], pendingItems: [] }, 0);
      if (getWeeklySummary().days !== 1) throw new Error("missing fixture");
    `], { env, cwd: join(import.meta.dir, "..") });
    expect(seed.exitCode, seed.stderr.toString()).toBe(0);

    const [bun, ...flags] = testBun;
    const child = Bun.spawnSync([
      bun, "test", ...flags, join(import.meta.dir, "tracker.test.ts"),
      "--test-name-pattern", "returns empty summary|formats summary text",
    ], { env });
    expect(child.exitCode, child.stderr.toString()).toBe(0);
  } finally {
    rmSync(home, { recursive: true });
  }
}, 30_000);
