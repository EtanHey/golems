import { expect, it, spyOn } from "bun:test";
import { join } from "node:path";
import { testBun } from "../../../shared/src/test-bun";
import { executePlan } from "../pipeline/executor";

it("B20 returns failed video and still jobs as HTTP errors", () => {
  const child = Bun.spawnSync([...testBun, join(import.meta.dir, "helpers/render-failure.ts")], {
    env: { PATH: process.env.PATH },
  });
  expect(child.stderr.toString()).toBe("");
  expect(child.exitCode).toBe(0);
  const rows = child.stdout.toString().trim().split("\n").map(line => JSON.parse(line));
  expect(rows.map(row => row.route)).toEqual(["render", "still"]);
  for (const row of rows) {
    expect(row.code).toBe(500);
    expect(row.job.status).toBe("failed");
    expect(row.job.error).toBe("Missing composition");
  }
}, 30000);

it("B20 stops on an unfinished job even with HTTP 200 and keeps earlier outputs", async () => {
  const send = spyOn(globalThis, "fetch")
    .mockResolvedValueOnce(Response.json({ status: "done", outputPath: "first.mp4" }))
    .mockResolvedValueOnce(Response.json({ status: "rendering" }))
    .mockResolvedValueOnce(Response.json({ status: "rendering" }));
  try {
    const result = await executePlan({
      success: true, reasoning: "", confidence: 1, isMultiPipeline: true,
      steps: ["First", "Missing", "Skipped"].map(compositionId => ({
        pipelineId: "remotion", input: "", reason: "", params: { compositionId }, outputFormat: "mp4",
      })),
    });
    expect(result.success).toBe(false);
    expect(result.error).toContain("Render did not complete");
    expect(result.outputs.map(output => output.outputPath)).toEqual(["first.mp4"]);
    expect(send).toHaveBeenCalledTimes(2);
  } finally {
    send.mockRestore();
  }
});
