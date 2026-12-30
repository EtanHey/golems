import { mock } from "bun:test";
import assert from "node:assert/strict";
import { handleRequest } from "../../http-service";

mock.module("@golems/shared/lib/llm", () => ({ runLLMJSON: async () => null }));
mock.module("@remotion/bundler", () => ({ bundle: async () => "fixture" }));
mock.module("@remotion/renderer", () => ({
  selectComposition: async ({ id }: { id: string }) => ({ id }),
  renderMedia: async ({ composition }: { composition: { id: string } }) => ({
    buffer: composition.id === "Empty" ? null : Buffer.from("movie"),
  }),
  renderStill: async () => ({ buffer: Buffer.from("frame") }),
}));

globalThis.fetch = ((url, init) => handleRequest(new Request(url, init))) as typeof fetch;
function post(path: string, body: unknown) {
  return handleRequest(new Request("http://localhost/api/" + path, {
    method: "POST", body: JSON.stringify(body),
  }));
}

const demo = await post("pipeline/execute", { idea: "Animated code demo" });
const result = await demo.json();
assert.equal(demo.status, 200, "demo should return media");
assert.equal(result.execution.outputs[0].outputBase64, Buffer.from("movie").toString("base64"));
assert.equal(result.execution.outputs[0].mimeType, "video/mp4");
const still = await post("remotion/still", { compositionId: "Poster" });
assert.equal(still.status, 200);
const frame = await still.json();
assert.equal(frame.imageBase64, Buffer.from("frame").toString("base64"), "missing still bytes");
assert.equal(frame.mimeType, "image/png");
const empty = await post("remotion/render", { compositionId: "Empty" });
assert.equal(empty.status, 500);
assert.match((await empty.json()).error, /no media/i);
console.log("outputs verified");

process.argv = ["bun", "pipeline.ts", "route", "Animated code demo", "--execute"];
await import("../../../scripts/pipeline");
