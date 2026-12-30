import { expect, it, spyOn } from "bun:test";
import { executePlan } from "../pipeline/executor";
import type { PipelineStep } from "../pipeline/router";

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
