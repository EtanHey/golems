import { expect, test } from "bun:test";
import { executePlan } from "../pipeline/executor";
import type { PipelineStep } from "../pipeline/router";

const video: PipelineStep = {
  pipelineId: "remotion", input: "demo", reason: "video", outputFormat: "mp4", params: {},
};
const chart: PipelineStep = {
  pipelineId: "dataviz", input: "brain metrics", reason: "chart", outputFormat: "svg", params: {},
};

async function execute(steps: PipelineStep[]) {
  const requests: Record<string, unknown>[] = [];
  const server = Bun.serve({
    hostname: "127.0.0.1",
    port: 0,
    async fetch(req) {
      const body = await req.json() as Record<string, unknown>;
      requests.push(body);
      if (new URL(req.url).pathname === "/api/remotion/render") {
        return Response.json(body.compositionId === "Missing"
          ? { status: "failed", error: "Missing composition" }
          : { status: "done", outputPath: "demo.mp4" });
      }
      const type = body.type ?? "brain";
      if (type !== "brain") {
        return Response.json({ error: `Unknown type: ${type}` }, { status: 400 });
      }
      return Response.json({
        success: true, type, format: "linkedin", mimeType: "image/png", imageBase64: "iVBORw0KGgo=",
      });
    },
  });
  try {
    const result = await executePlan({
      success: true, steps, reasoning: "fixture", confidence: 1, isMultiPipeline: steps.length > 1,
    }, { serviceUrl: server.url.origin });
    return { result, requests };
  } finally {
    server.stop(true);
  }
}

test("failed render jobs stop the plan even on HTTP success", async () => {
  const { result, requests } = await execute([video, { ...video, params: { compositionId: "Missing" } }, chart]);
  expect(result.success).toBe(false);
  expect(result.error).toContain("Missing composition");
  expect(requests).toHaveLength(2);
  expect(result.outputs).toHaveLength(1);
  expect(result.outputs[0]).toMatchObject({ outputPath: "demo.mp4", mimeType: "video/mp4" });
});

test("chart output uses the returned media type", async () => {
  const { result } = await execute([{ ...chart, params: { type: "brain" } }]);
  expect(result.success).toBe(true);
  expect(result.outputs[0]).toMatchObject({ mimeType: "image/png", outputBase64: "iVBORw0KGgo=" });
});

test("charts use the service default without overriding explicit types", async () => {
  const { result } = await execute([chart]);
  expect(result.success).toBe(true);
  expect(result.outputs[0].metadata?.type).toBe("brain");
  const explicit = await execute([{ ...chart, params: { type: "unknown" } }]);
  expect(explicit.result.error).toContain("Unknown type: unknown");
});
