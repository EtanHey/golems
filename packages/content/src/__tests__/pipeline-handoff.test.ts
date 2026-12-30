import { expect, it, spyOn } from "bun:test";
import { existsSync, mkdtempSync, readFileSync, readdirSync, rmdirSync, unlinkSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { testBun } from "../../../shared/src/test-bun";
import { executePlan } from "../pipeline/executor";
import type { PipelineStep } from "../pipeline/router";

it("route --execute saves chart bytes at the printed path and rejects unknown MIME types", () => {
  const dir = mkdtempSync(join(tmpdir(), "pipeline-"));
  const out = join(dir, "out");
  const runChart = (mimeType: string) => Bun.spawnSync([...testBun, "-e", `
    import { mock } from "bun:test";
    mock.module("@golems/shared/lib/llm", () => ({ runLLMJSON: async () => null }));
    globalThis.fetch = async () => Response.json({
      success: true, imageBase64: "iVBORw0KGgo=", mimeType: ${JSON.stringify(mimeType)}
    });
    process.chdir(${JSON.stringify(dir)});
    process.argv = ["bun", "pipeline.ts", "route", "Brain chart", "--execute"];
    await import("./pipeline.ts");
  `], { cwd: join(import.meta.dir, "../../scripts"), env: { PATH: process.env.PATH } });
  try {
    const chart = runChart("image/png");
    expect(chart.exitCode, chart.stderr.toString()).toBe(0);
    const path = chart.stdout.toString().match(/dataviz: (out\/dataviz-[\da-f-]{36}\.png) \[image\/png\]/)?.[1];
    expect(path).toBeDefined();
    expect(readFileSync(join(dir, path!)).toString("base64")).toBe("iVBORw0KGgo=");
    const unknown = runChart("image/unknown");
    expect(unknown.exitCode).toBe(1);
    expect(unknown.stderr.toString()).toContain("image/unknown");
    expect(readdirSync(out)).toHaveLength(1);
  } finally {
    if (existsSync(out)) {
      for (const file of readdirSync(out)) unlinkSync(join(out, file));
      rmdirSync(out);
    }
    rmdirSync(dir);
  }
}, 30000);

const image: PipelineStep = {
  pipelineId: "comfyui", reason: "", input: "sky", outputFormat: "png", params: {},
};
const video: PipelineStep = {
  pipelineId: "remotion", reason: "", input: "$previous", outputFormat: "mp4",
  params: { compositionId: "ProductHero", inputProps: { title: "Sky" } },
};

function run(...steps: PipelineStep[]) {
  return executePlan({ steps, success: true, confidence: 1, reasoning: "", isMultiPipeline: steps.length > 1 });
}

it("rejects an input-only ProductHero handoff before rendering the stock scene", async () => {
  const send = spyOn(globalThis, "fetch")
    .mockResolvedValueOnce(Response.json({ imageBase64: "c2t5", mimeType: "image/png" }))
    .mockResolvedValueOnce(Response.json({ status: "done", outputPath: "stock.mp4" }));
  try {
    const result = await run(image, video);
    expect(result.success).toBe(false);
    expect(result.error).toContain("Place $previous in params.inputProps");
    expect(result.outputs).toHaveLength(1);
    expect(send).toHaveBeenCalledTimes(1);
  } finally {
    send.mockRestore();
  }
});

it("B21 passes the generated path into the next render only when requested", async () => {
  const send = spyOn(globalThis, "fetch")
    .mockResolvedValueOnce(Response.json({ imagePath: "generated.png" }))
    .mockResolvedValueOnce(Response.json({ status: "done", outputPath: "first.mp4" }))
    .mockResolvedValueOnce(Response.json({ status: "done", outputPath: "second.mp4" }));
  try {
    const scene = { type: "title-card", title: "Sky", durationInFrames: 60, background: { type: "image", value: "$previous" } };
    const dependent = { ...video, params: { ...video.params, inputProps: { scenes: [scene] } } };
    const result = await run(image, dependent, { ...video, input: "independent" });
    expect(result.success).toBe(true);
    expect(result.outputs[0].outputPath).toBe("generated.png");
    const props = send.mock.calls.slice(1).map(([, init]) => JSON.parse(String(init?.body)).inputProps);
    expect(props).toEqual([
      { scenes: [{ ...scene, background: { type: "image", value: "generated.png" } }] },
      { title: "Sky" },
    ]);
  } finally {
    send.mockRestore();
  }
});

it("B21 embeds a browser-readable image in a nested scene without editing the plan", async () => {
  const send = spyOn(globalThis, "fetch")
    .mockResolvedValueOnce(Response.json({ mimeType: "image/webp", imageBase64: "YWJj", imagePath: "local.png" }))
    .mockResolvedValueOnce(Response.json({ status: "done", outputPath: "clip.mp4" }));
  const background = { type: "image", value: "$previous" };
  const scenes = [{ type: "title-card", title: "Sky", durationInFrames: 60, background }];
  try {
    const result = await run(image, { ...video, params: { ...video.params, inputProps: { scenes } } });
    expect(result.success).toBe(true);
    const props = JSON.parse(String(send.mock.calls[1][1]?.body)).inputProps;
    expect(props.scenes[0].background.value).toBe("data:image/webp;base64,YWJj");
    expect(props.input).toBeUndefined();
    expect(background.value).toBe("$previous");
  } finally {
    send.mockRestore();
  }
});

it("B21 stops before sending a dependent step with no artifact", async () => {
  const send = spyOn(globalThis, "fetch").mockResolvedValue(Response.json({}));
  try {
    expect((await run(video)).error).toContain("Missing previous output");
    const missing = await run(image, video);
    expect(missing.error).toBe("comfyui returned no file or data");
    expect(missing.outputs).toEqual([]);
    expect((await run({ ...image, input: "$previous" })).error).toContain("Unsupported previous output");
    expect(send).toHaveBeenCalledTimes(1);
  } finally {
    send.mockRestore();
  }
});
