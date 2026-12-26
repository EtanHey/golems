import { expect, it, spyOn } from "bun:test";
import * as llm from "@golems/shared/lib/llm";
import { executePlan, routeIdea, type RoutingResult } from "../pipeline";

it("routes a composition and sends its props and output directory to the renderer", async () => {
  const plan: RoutingResult = {
    success: true, steps: [{
      pipelineId: "remotion", reason: "video", input: "demo", outputFormat: "mp4",
      params: { compositionId: "ProductHero", inputProps: { title: "Demo" } },
    }],
    confidence: 0.9, reasoning: "demo", isMultiPipeline: false,
  };
  const router = spyOn(llm, "runLLMJSON").mockResolvedValue(plan);
  const send = spyOn(globalThis, "fetch").mockResolvedValue(Response.json({
    status: "done", outputPath: "clips/remotion-output.mp4",
  }));
  try {
    const routed = await routeIdea({ idea: "demo" });
    const result = await executePlan(routed, { serviceUrl: "http://localhost:4000", outputDir: "clips" });
    expect(result.success).toBe(true);
    expect(result.outputs[0]).toMatchObject({ outputPath: "clips/remotion-output.mp4", mimeType: "video/mp4" });
    const [url, options] = send.mock.calls[0];
    expect(url).toBe("http://localhost:4000/api/remotion/render");
    expect(options?.method).toBe("POST");
    expect(JSON.parse(String(options?.body))).toEqual({
      ...plan.steps[0].params, outputPath: "clips/remotion-output.mp4",
    });
  } finally {
    send.mockRestore();
    router.mockRestore();
  }
});

it("falls back to a single step for unavailable or unknown routes", async () => {
  const router = spyOn(llm, "runLLMJSON").mockResolvedValue(null);
  try {
    for (const [idea, pipelineId] of [
      ["weekly report", "dataviz"], ["unclassified", "dataviz"],
      ["illustration", "comfyui"], ["animate a background", "remotion"],
    ]) {
      const result = await routeIdea({ idea, preferredFormat: "gif" });
      expect(result.isMultiPipeline).toBe(false);
      expect(result.steps).toHaveLength(1);
      expect(result.steps[0]).toMatchObject({ pipelineId, input: idea, outputFormat: "gif" });
    }
    const plan = await routeIdea({ idea: "report" });
    plan.steps[0].pipelineId = "unknown";
    router.mockResolvedValueOnce(plan);
    const fallback = await routeIdea({ idea: "illustration" });
    expect(fallback.steps[0].pipelineId).toBe("comfyui");
  } finally {
    router.mockRestore();
  }
});

it("preserves service diagnostics and skips invalid plans without sending requests", async () => {
  const router = spyOn(llm, "runLLMJSON").mockResolvedValue(null);
  const send = spyOn(globalThis, "fetch").mockResolvedValue(
    Response.json({ error: "Renderer offline" }, { status: 503 }));
  try {
    const plan = await routeIdea({ idea: "illustration" });
    const result = await executePlan(plan);
    expect(result.success).toBe(false);
    expect(result.error).toContain("503: Renderer offline");
    expect(result.outputs).toEqual([]);
    expect((await executePlan({ ...plan, steps: [] })).success).toBe(false);
    plan.steps[0].pipelineId = "unknown";
    expect((await executePlan(plan)).error).toContain("Pipeline not found");
    expect(send).toHaveBeenCalledTimes(1);
  } finally {
    send.mockRestore();
    router.mockRestore();
  }
});
