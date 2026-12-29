import { describe, expect, it, spyOn } from "bun:test";
import * as llm from "@golems/shared/lib/llm";
import { executePlan, routeIdea, type RoutingResult } from "../pipeline";

it("scales a dense unit embedding to the top of the aesthetic range", () => {
  const probe = Bun.spawnSync(["python3", "-c", `
import contextlib, runpy, sys
from types import SimpleNamespace
from unittest.mock import MagicMock

sys.modules["numpy"] = SimpleNamespace(abs=lambda xs: list(map(abs, xs)), mean=lambda xs: sum(xs)/len(xs))
sys.modules["PIL"] = SimpleNamespace(Image=SimpleNamespace(Image=object))
sys.modules["torch"] = SimpleNamespace(no_grad=contextlib.nullcontext)
backend = sys.modules["transformers"] = MagicMock()
backend.CLIPProcessor.from_pretrained.return_value.return_value = {}
features = backend.CLIPModel.from_pretrained.return_value.get_image_features.return_value
vector = features.__truediv__.return_value.cpu.return_value.numpy.return_value
score = runpy.run_path("quality-score.py")["compute_aesthetic_score"]
for values in ([768**-0.5] * 768, [1] + [0] * 767):
    vector.flatten.return_value = values
    print(score(None))
`], { cwd: import.meta.dir + "/../../scripts", env: { PATH: process.env.PATH } });
  expect(probe.exitCode).toBe(0);
  const [dense, sparse] = probe.stdout.toString().trim().split("\n").map(Number);
  expect(dense).toBeCloseTo(10);
  expect(sparse).toBe(1);
});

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

describe("executePlan", () => {
  const plan: RoutingResult = {
    success: true, reasoning: "Render a chart and video", confidence: 1, isMultiPipeline: true,
    steps: [
      { pipelineId: "dataviz", input: "chart", reason: "plot", outputFormat: "png", params: { type: "bar" } },
      { pipelineId: "remotion", input: "video", reason: "animate", outputFormat: "mp4", params: { compositionId: "Preview" } },
    ],
  };
  const context = { serviceUrl: "https://render.invalid", project: "sample" };

  it("posts the steps in order and returns each render in that order", async () => {
    const request = spyOn(globalThis, "fetch")
      .mockResolvedValueOnce(Response.json({ outputPath: "chart.png", qualityPassed: true }))
      .mockResolvedValueOnce(Response.json({ status: "done", outputPath: "clip.mp4" }));
    try {
      const result = await executePlan(plan, context);
      expect(request.mock.calls.map(([url, options]) => [
        url, options?.method, JSON.parse(options?.body as string),
      ])).toEqual([
        ["https://render.invalid/api/dataviz/render", "POST", { type: "bar", format: "linkedin", project: "sample" }],
        ["https://render.invalid/api/remotion/render", "POST", { compositionId: "Preview", inputProps: {} }],
      ]);
      expect(result.success).toBe(true);
      expect(result.outputs).toHaveLength(2);
      expect(result.outputs[0]).toMatchObject({ pipelineId: "dataviz", outputPath: "chart.png", mimeType: "image/png", qualityScore: 1 });
      expect(result.outputs[1]).toMatchObject({ pipelineId: "remotion", outputPath: "clip.mp4", mimeType: "video/mp4" });
    } finally {
      request.mockRestore();
    }
  });

  it("stops at the failed render and keeps only completed outputs", async () => {
    const request = spyOn(globalThis, "fetch")
      .mockResolvedValueOnce(Response.json({ outputPath: "chart.png" }))
      .mockResolvedValueOnce(Response.json({ status: "failed", error: "bad frame" }));
    try {
      const result = await executePlan({ ...plan, steps: [...plan.steps, plan.steps[0]] }, context);
      expect(request).toHaveBeenCalledTimes(2);
      expect(result.success).toBe(false);
      expect(result.error).toBe("Step remotion failed: bad frame");
      expect(result.outputs.map(output => output.outputPath)).toEqual(["chart.png"]);
    } finally {
      request.mockRestore();
    }
  });
});
