import { mock } from "bun:test";
import assert from "node:assert/strict";
import { mkdtempSync, readFileSync, rmdirSync, unlinkSync, writeFileSync } from "node:fs";
import { dirname, join } from "node:path";
import { executePlan } from "../../pipeline/executor";
import { handleRequest } from "../../http-service";

const outputDir = mkdtempSync(join(import.meta.dir, "clips-"));
const files = new Set<string>();
let startSecond!: () => void;
const firstWritten = new Promise<void>(resolve => { startSecond = resolve; });
let release!: () => void;
const secondWritten = new Promise<void>(resolve => { release = resolve; });
mock.module("@remotion/bundler", () => ({ bundle: async () => "fixture" }));
mock.module("@remotion/renderer", () => ({
  selectComposition: async ({ id }: { id: string }) => ({ id }),
  renderStill: async ({ output, imageFormat }: { output: string; imageFormat: string }) => {
    assert.equal(dirname(output), outputDir);
    files.add(output);
    writeFileSync(output, imageFormat);
  },
  renderMedia: async ({ composition, outputLocation, codec }: {
    composition: { id: string }; outputLocation: string; codec: string;
  }) => {
    assert.equal(dirname(outputLocation), outputDir);
    files.add(outputLocation);
    writeFileSync(outputLocation, composition.id === "Format" ? codec : composition.id);
    // The first response cannot complete until the other plan has written.
    if (composition.id === "First") {
      startSecond();
      await secondWritten;
    }
    if (composition.id === "Second") release();
  },
}));
globalThis.fetch = ((url, init) => handleRequest(new Request(url, init))) as typeof fetch;

function run(outputFormat: "mp4" | "gif" | "png", ...ids: string[]) {
  return executePlan({
    success: true, reasoning: "", confidence: 1, isMultiPipeline: ids.length > 1,
    steps: ids.map(compositionId => ({
      pipelineId: "remotion", input: "", reason: "", params: { compositionId }, outputFormat,
    })),
  }, { outputDir });
}

async function overlap() {
  const first = run("mp4", "First", "Third");
  await firstWritten;
  const [a, b] = await Promise.all([first, run("mp4", "Second")]);
  assert.ok(a.success, a.error);
  assert.ok(b.success, b.error);
  const paths = [...a.outputs, ...b.outputs].map(o => o.outputPath!);
  assert.equal(new Set(paths).size, 3, "render paths collided");
  assert.deepEqual(paths.map(p => readFileSync(p, "utf8")), ["First", "Third", "Second"]);
  console.log("files verified");
}

async function formats() {
  for (const format of ["gif", "png"] as const) {
    const result = await run(format, "Format");
    assert.ok(result.success, result.error);
    const { outputPath, mimeType } = result.outputs[0];
    assert.equal(readFileSync(outputPath!, "utf8"), format, "wrong render codec");
    assert.ok(outputPath!.endsWith("." + format));
    assert.equal(mimeType, "image/" + format);
  }
  console.log("formats verified");
}

try {
  if (process.argv[2] === "formats") await formats();
  else await overlap();
} finally {
  for (const file of files) unlinkSync(file);
  rmdirSync(outputDir);
}
