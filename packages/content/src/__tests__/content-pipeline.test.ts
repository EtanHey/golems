import { describe, expect, it, spyOn } from "bun:test";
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
  const send = spyOn(globalThis, "fetch").mockImplementation((async (_, init) =>
    Response.json({ status: "done", outputPath: JSON.parse(String(init?.body)).outputPath })) as typeof fetch);
  try {
    const routed = await routeIdea({ idea: "demo" });
    const result = await executePlan(routed, { serviceUrl: "http://localhost:4000", outputDir: "clips" });
    expect(result.success).toBe(true);
    const { outputPath } = result.outputs[0];
    expect(outputPath).toMatch(/^clips\/remotion-[\da-f-]+\.mp4$/);
    expect(result.outputs[0].mimeType).toBe("video/mp4");
    const [url, options] = send.mock.calls[0];
    expect(url).toBe("http://localhost:4000/api/remotion/render");
    expect(options?.method).toBe("POST");
    expect(JSON.parse(String(options?.body))).toEqual({
      ...plan.steps[0].params, outputPath, format: "mp4",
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

describe("executePlan", () => {
  function chartResponse(body: BodyInit | null | undefined) {
    const { type = "brain", format } = JSON.parse(String(body));
    if (type !== "brain") {
      return Response.json({ error: `Unknown type: ${type}` }, { status: 400 });
    }
    return Response.json({
      success: true, type, format, imageBase64: "iVBORw0KGgo=", mimeType: "image/png",
    });
  }

  const plan: RoutingResult = {
    success: true, reasoning: "Render a chart and video", confidence: 1, isMultiPipeline: true,
    steps: [
      { pipelineId: "dataviz", input: "chart", reason: "plot", outputFormat: "png", params: { type: "brain" } },
      { pipelineId: "remotion", input: "video", reason: "animate", outputFormat: "mp4", params: { compositionId: "CodeShowcase" } },
    ],
  };
  const context = { serviceUrl: "https://render.invalid", project: "sample" };

  it("posts the steps in order and returns each render in that order", async () => {
    const request = spyOn(globalThis, "fetch")
      .mockImplementation((async (url, init) => String(url).endsWith("/api/dataviz/render")
        ? chartResponse(init?.body)
        : Response.json({ status: "done", imageBase64: "Y2xpcA==", mimeType: "video/mp4" })) as typeof fetch);
    try {
      const rejected = await executePlan({
        ...plan, steps: [{ ...plan.steps[0], params: { type: "bar" } }, plan.steps[1]],
      }, context);
      expect(rejected.success).toBe(false);
      expect(rejected.error).toContain("400: Unknown type: bar");
      expect(rejected.outputs).toEqual([]);
      expect(request).toHaveBeenCalledTimes(1);
      request.mockClear();
      const result = await executePlan(plan, context);
      expect(result.success, "ordered chart rejected by service").toBe(true);
      expect(request.mock.calls.map(([url, options]) => [
        url, options?.method, JSON.parse(options?.body as string),
      ])).toEqual([
        ["https://render.invalid/api/dataviz/render", "POST", { type: "brain", format: "linkedin", project: "sample" }],
        ["https://render.invalid/api/remotion/render", "POST", { compositionId: "CodeShowcase", inputProps: {}, format: "mp4" }],
      ]);
      expect(result.outputs).toHaveLength(2);
      expect(result.outputs[0]).toMatchObject({ pipelineId: "dataviz", outputBase64: "iVBORw0KGgo=", mimeType: "image/png" });
      expect(result.outputs[0].outputPath).toBeUndefined();
      expect(result.outputs[1]).toMatchObject({ pipelineId: "remotion", outputBase64: "Y2xpcA==", mimeType: "video/mp4" });
    } finally {
      request.mockRestore();
    }
  });

  it("keeps file paths and quality feedback from the image generator", async () => {
    const request = spyOn(globalThis, "fetch").mockResolvedValueOnce(Response.json({
      imagePath: "sky.png", imageBase64: "c2t5", qualityPassed: true,
    }));
    try {
      const result = await executePlan({
        ...plan, isMultiPipeline: false,
        steps: [{ pipelineId: "comfyui", input: "sky", reason: "illustration", outputFormat: "png", params: {} }],
      }, context);
      expect(result.success).toBe(true);
      expect(result.outputs[0]).toMatchObject({ outputPath: "sky.png", mimeType: "image/png", qualityScore: 1 });
    } finally {
      request.mockRestore();
    }
  });

  it("stops at the failed render and keeps only completed outputs", async () => {
    const request = spyOn(globalThis, "fetch")
      .mockImplementationOnce((async (_, init) => chartResponse(init?.body)) as typeof fetch)
      .mockResolvedValueOnce(Response.json({ status: "failed", error: "bad frame" }));
    try {
      const result = await executePlan({ ...plan, steps: [...plan.steps, plan.steps[0]] }, context);
      expect(request).toHaveBeenCalledTimes(2);
      expect(result.success).toBe(false);
      expect(result.error).toBe("Step remotion failed: bad frame");
      expect(result.outputs.map(output => output.outputBase64)).toEqual(["iVBORw0KGgo="]);
    } finally {
      request.mockRestore();
    }
  });
});
