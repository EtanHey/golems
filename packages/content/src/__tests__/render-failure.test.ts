import { expect, it, spyOn } from "bun:test";
import { join } from "node:path";
import { testBun } from "../../../shared/src/test-bun";
import { executePlan } from "../pipeline/executor";

it("stops before an independent step when a completed render has no media", async () => {
  const send = spyOn(globalThis, "fetch").mockImplementation((async () =>
    Response.json({ status: "done", outputPath: " ", imageBase64: "" })) as typeof fetch);
  try {
    const result = await executePlan({
      success: true, reasoning: "", confidence: 1, isMultiPipeline: true,
      steps: ["Empty", "Independent"].map(compositionId => ({
        pipelineId: "remotion", input: "demo", reason: "", params: { compositionId }, outputFormat: "mp4",
      })),
    });
    expect(result.success).toBe(false);
    expect(result.error).toBe("remotion returned no file or data");
    expect(result.outputs).toEqual([]);
    expect(send).toHaveBeenCalledTimes(1);
  } finally {
    send.mockRestore();
  }
});

it("pipeline CLI refuses a completed render without a file or bytes", () => {
  const child = Bun.spawnSync([...testBun, "-e", `
    import { mock } from "bun:test";
    mock.module("@golems/shared/lib/llm", () => ({ runLLMJSON: async () => null }));
    globalThis.fetch = async () => Response.json({ status: "done" });
    process.argv = ["bun", "pipeline.ts", "route", "animate a background", "--execute"];
    await import("./pipeline.ts");
  `], { cwd: join(import.meta.dir, "../../scripts"), env: { PATH: process.env.PATH } });
  expect(child.exitCode).toBe(1);
  expect(child.stderr.toString()).toContain("remotion returned no file or data");
  expect(child.stdout.toString()).not.toMatch(/Done in|\(base64\)/);
}, 30000);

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
