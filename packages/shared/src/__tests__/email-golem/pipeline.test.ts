import { testBun } from "../../test-bun";
import { describe, expect, it } from "bun:test";
import { mkdtempSync, readdirSync, rmSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";

function runPipeline(mode: string) {
  const home = mkdtempSync(join(tmpdir(), "email-pipeline-fixture-"));
  try {
    const result = Bun.spawnSync(
      [...testBun, join(import.meta.dir, "pipeline.fixture.ts"), mode],
      {
        env: {
          TMPDIR: process.env.TMPDIR,
          PATH: process.env.PATH ?? "/usr/bin:/bin",
          HOME: home,
          STATE_BACKEND: "supabase",
          BUN_RUNTIME_TRANSPILER_CACHE_PATH: "0",
        },
        stdout: "pipe",
        stderr: "pipe",
      },
    );
    expect(result.exitCode).toBe(0);
    const output = result.stdout.toString();
    const receipt = output
      .split("\n")
      .find((line) => line.startsWith("PIPELINE_EFFECTS="));
    if (!receipt) throw new Error("Synthetic pipeline receipt missing");
    return {
      effects: {
        ...JSON.parse(receipt.slice("PIPELINE_EFFECTS=".length)),
        saved: readdirSync(home, { recursive: true, withFileTypes: true })
          .filter((entry) => !entry.isDirectory())
          .map((entry) => join(entry.parentPath, entry.name)),
      },
      output,
    };
  } finally {
    rmSync(home, { recursive: true, force: true });
  }
}

describe("email triage without delivery", () => {
  it("scores and routes without storage or delivery", () => {
    const { effects } = runPipeline("live-fixture");
    expect(effects.saved).toEqual([]);
    expect(effects.routed).toHaveLength(1);
    expect(effects.routed[0].type).toBe("email_routed");
    expect(effects.routed[0].data.targetGolem).toBe("recruitergolem");
    // Only deduplication state may be written, never sender or billing records.
    expect(effects.writes.sort()).toEqual(["lastEmailCheck", "processedEmailIds"]);
    expect(effects.state.lastEmailCheck).toEqual(expect.any(String));
    expect(effects.state.processedEmailIds).toEqual(["urgent", "subscription"]);
    expect(effects.requests).toBe(0);
  });

  it("dry-run keeps scoring and returns without writes or a delivery promise", () => {
    const { effects, output } = runPipeline("dry-run");
    expect(effects.routed).toEqual([]);
    expect(effects.saved).toEqual([]);
    expect(effects.state).toEqual({});
    expect(effects.writes).toEqual([]);
    expect(effects.requests).toBe(0);
    expect(output).toContain("Urgent: 1");
    expect(output).not.toContain("Would notify");
  });
});
