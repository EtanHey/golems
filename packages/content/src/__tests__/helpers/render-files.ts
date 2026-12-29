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
  renderStill: mock(),
  renderMedia: async ({ composition, outputLocation }: {
    composition: { id: string }; outputLocation: string;
  }) => {
    assert.equal(dirname(outputLocation), outputDir);
    files.add(outputLocation);
    writeFileSync(outputLocation, composition.id);
    // The first response cannot complete until the other plan has written.
    if (composition.id === "First") {
      startSecond();
      await secondWritten;
    }
    if (composition.id === "Second") release();
  },
}));
globalThis.fetch = ((url, init) => handleRequest(new Request(url, init))) as typeof fetch;

function run(...ids: string[]) {
  return executePlan({
    success: true, reasoning: "", confidence: 1, isMultiPipeline: ids.length > 1,
    steps: ids.map(compositionId => ({
      pipelineId: "remotion", input: "", reason: "", params: { compositionId }, outputFormat: "mp4",
    })),
  }, { outputDir });
}

try {
  const first = run("First", "Third");
  await firstWritten;
  const [a, b] = await Promise.all([first, run("Second")]);
  assert.ok(a.success, a.error);
  assert.ok(b.success, b.error);
  const paths = [...a.outputs, ...b.outputs].map(o => o.outputPath!);
  assert.equal(new Set(paths).size, 3, "render paths collided");
  assert.deepEqual(paths.map(p => readFileSync(p, "utf8")), ["First", "Third", "Second"]);
  console.log("files verified");
} finally {
  for (const file of files) unlinkSync(file);
  rmdirSync(outputDir);
}
