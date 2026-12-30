import { expect, it, spyOn } from "bun:test";
import { readFileSync } from "node:fs";
import { join } from "node:path";
import { testBun } from "../../../shared/src/test-bun";
import * as llm from "@golems/shared/lib/llm";
import { executePlan, getRegistry, routeIdea } from "../pipeline";
import { handleRequest } from "../http-service";
import schedule from "../../workflows/data-viz-schedule.json";

it("declines retired data videos on model and fallback routes while preserving ordinary videos", async () => {
  const router = spyOn(llm, "runLLMJSON").mockResolvedValue(null);
  try {
    const video = await routeIdea({ idea: "video" });
    for (const response of [video, null]) {
      router.mockResolvedValue(response);
      for (const source of ["jobs", "finance", "activity"]) {
        for (const idea of [`animated ${source} chart`, `${source} report video`]) {
          expect(await routeIdea({ idea })).toMatchObject({
            success: false, steps: [],
            reasoning: `Unsupported data source: ${source}. Only brain is available.`,
          });
        }
      }
      for (const idea of ["animate our activity page", "video about finance", "animated Brain activity chart"]) {
        expect((await routeIdea({ idea })).steps[0].pipelineId).toBe("remotion");
      }
    }
  } finally {
    router.mockRestore();
  }
});

it("routes the documented data examples offline and reports a declined CLI route", async () => {
  const root = join(import.meta.dir, "../..");
  const docs = readFileSync(join(root, "CLAUDE.md"), "utf8").split("## Pipeline Intelligence")[1];
  const cli = readFileSync(join(root, "scripts/pipeline.ts"), "utf8");
  const router = spyOn(llm, "runLLMJSON").mockResolvedValue(null);
  try {
    for (const example of [docs.match(/idea: "([^"]+)"/), docs.match(/pipeline route "([^"]+)"/),
      cli.match(/pipeline route "([^"]+)"/), cli.split("Examples:")[1].match(/pipeline route "([^"]+)"/)]) {
      expect(example).not.toBeNull();
      const plan = await routeIdea({ idea: example![1] });
      expect(plan.success, "documented route was declined").toBe(true);
      expect(plan.steps[0]).toMatchObject({ pipelineId: "dataviz", params: { type: "brain" } });
    }
  } finally {
    router.mockRestore();
  }
  const child = Bun.spawnSync([...testBun, "-e", `
    import { mock } from "bun:test";
    mock.module("@golems/shared/lib/llm", () => ({ runLLMJSON: async () => null }));
    process.argv = ["bun", "pipeline.ts", "route", "Weekly job market bar chart"];
    await import("./pipeline.ts");
  `], { cwd: join(root, "scripts"), env: { PATH: process.env.PATH } });
  expect(child.exitCode).toBe(1);
  expect(child.stderr.toString()).toContain("Unsupported data source");
  expect(child.stdout.toString()).not.toContain("Executing pipeline");
}, 30000);

it("routes generated data charts before generic image generation", async () => {
  const router = spyOn(llm, "runLLMJSON").mockResolvedValue(null);
  const send = spyOn(globalThis, "fetch").mockImplementation((async () =>
    Response.json({ success: true, type: "brain", format: "linkedin", imageBase64: "iVBORw0KGgo=", mimeType: "image/png" })
  ) as typeof fetch);
  const execute = (idea: string) => handleRequest(new Request("http://localhost/api/pipeline/execute", {
    method: "POST", body: JSON.stringify({ idea }),
  }));
  try {
    const brain = await routeIdea({ idea: "generate a BrainLayer chart" });
    expect(brain.steps[0].pipelineId).toBe("dataviz");
    expect(brain.steps[0].params.type).toBe("brain");
    const report = await execute("generate a BrainLayer chart for the finance team");
    expect(report.status).toBe(200);
    expect((await report.json()).execution.outputs[0]).toMatchObject({
      pipelineId: "dataviz", outputBase64: "iVBORw0KGgo=", mimeType: "image/png",
    });
    expect(new URL(String(send.mock.calls[0][0])).pathname).toBe("/api/dataviz/render");
    expect(JSON.parse(String(send.mock.calls[0][1]?.body))).toEqual({ type: "brain", format: "linkedin" });
    for (const idea of ["generate a jobs chart", "generate a finance report", "generate an activity infographic"]) {
      const result = await routeIdea({ idea });
      expect(result.success).toBe(false);
      expect(result.steps).toEqual([]);
      expect(result.reasoning).toContain("Unsupported data source");
      const response = await execute(idea);
      expect(response.status).toBe(422);
      expect((await response.json()).routing.reasoning).toBe(result.reasoning);
    }
    expect(send).toHaveBeenCalledTimes(1);
    expect((await routeIdea({ idea: "generate a finance illustration" })).steps[0].pipelineId).toBe("comfyui");
    expect((await routeIdea({ idea: "generate a fantasy star chart" })).steps[0].pipelineId).toBe("comfyui");
  } finally {
    send.mockRestore();
    router.mockRestore();
  }
});

it("distinguishes the BrainLayer source from a finance or jobs audience", async () => {
  const router = spyOn(llm, "runLLMJSON").mockResolvedValue(null);
  try {
    const explicit = await routeIdea({ idea: "BrainLayer store counts" });
    for (const team of ["finance", "jobs"]) {
      const idea = `BrainLayer store counts for the ${team} team`;
      router.mockResolvedValueOnce(explicit);
      for (const plan of [await routeIdea({ idea }), await routeIdea({ idea })]) {
        expect(plan.success).toBe(true);
        expect(plan.steps[0]).toMatchObject({ pipelineId: "dataviz", params: { type: "brain" } });
      }
    }
    router.mockResolvedValueOnce(explicit);
    expect((await routeIdea({ idea: "finance report for the BrainLayer team" })).success).toBe(false);
  } finally {
    router.mockRestore();
  }
});

it("B18 routes a brain report through the data endpoint with or without explicit params", async () => {
  const router = spyOn(llm, "runLLMJSON").mockResolvedValue(null);
  const previous = process.env.BRAINLAYER_OBSERVABILITY_PATH;
  process.env.BRAINLAYER_OBSERVABILITY_PATH = import.meta.path + ".missing";
  const send = spyOn(globalThis, "fetch").mockImplementation(((url, init) =>
    handleRequest(new Request(url, init))) as typeof fetch);
  try {
    const plan = await routeIdea({ idea: "Brain report" });
    expect(plan.steps[0].params.type).toBe("brain");
    expect(router.mock.calls[0][0]).toContain('params.type "brain"');
    plan.steps[0].params = {};
    const result = await executePlan(plan);
    expect(JSON.parse(String(send.mock.calls[0][1]?.body))).not.toHaveProperty("type");
    expect(result.error).toContain("503");
    expect(result.error).toContain("brain data unavailable");
  } finally {
    send.mockRestore();
    router.mockRestore();
    if (previous === undefined) delete process.env.BRAINLAYER_OBSERVABILITY_PATH;
    else process.env.BRAINLAYER_OBSERVABILITY_PATH = previous;
  }
});

it("B18 declines retired reports and keeps chart routing distinct from art", async () => {
  const router = spyOn(llm, "runLLMJSON").mockResolvedValue(null);
  try {
    for (const idea of ["jobs chart", "finance report", "activity report"]) {
      const plan = await routeIdea({ idea });
      expect(plan.success).toBe(false);
      expect(plan.steps).toEqual([]);
      expect(plan.reasoning).toContain("Unsupported data source");
    }
    expect((await routeIdea({ idea: "Brain activity chart" })).steps[0].pipelineId).toBe("dataviz");
    expect((await routeIdea({ idea: "abstract art" })).steps[0].pipelineId).toBe("comfyui");
    const plan = await routeIdea({ idea: "brain report" });
    plan.steps[0].params.type = "jobs";
    router.mockResolvedValueOnce(plan);
    expect((await routeIdea({ idea: "report" })).success).toBe(false);
    router.mockResolvedValueOnce({ ...plan, success: false, steps: [] });
    expect((await routeIdea({ idea: "report" })).success).toBe(false);
  } finally {
    router.mockRestore();
  }
});

it("B18 schedules and advertises only the supported source", () => {
  expect(getRegistry().get("dataviz")?.config?.types).toEqual(["brain"]);
  const sources = schedule.nodes.flatMap(node =>
    node.parameters.bodyParameters?.parameters.filter(p => p.name === "type").map(p => p.value) ?? []);
  expect(sources).toEqual(["brain"]);
  expect(schedule.connections["Every Monday 9am"].main[0].map(edge => edge.node)).toEqual(["Render Brain Stats"]);
});
