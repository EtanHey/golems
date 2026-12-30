import { mock } from "bun:test";
import assert from "node:assert/strict";

let attempts = 0;
let finish!: (location: string) => void;
let fail!: (reason: Error) => void;
mock.module("@remotion/bundler", () => ({
  bundle: () => {
    attempts++;
    return new Promise<string>((resolve, reject) => {
      finish = resolve;
      fail = reject;
    });
  },
}));
mock.module("@remotion/renderer", () => ({
  selectComposition: async ({ serveUrl }: { serveUrl: string }) => {
    assert.equal(serveUrl, "fresh");
    return {};
  },
  renderMedia: async () => ({ buffer: Buffer.from("clip") }),
  renderStill: async () => ({ buffer: Buffer.from("frame") }),
}));

const { renderVideo, renderThumbnail, clearBundleCache } = await import("../../render");
const options = { compositionId: "Fixture" };
const clip = renderVideo(options);
const still = renderThumbnail(options);
assert.equal(attempts, 1, "duplicate cold bundle");
finish("fresh");
assert.deepEqual((await Promise.all([clip, still])).map(job => job.status), ["done", "done"]);

clearBundleCache();
const failed = renderVideo(options);
fail(new Error("fixture bundle failed"));
assert.equal((await failed).error, "fixture bundle failed");
const retry = renderThumbnail(options);
assert.equal(attempts, 3);
const rejectOld = fail;
clearBundleCache();
const current = renderVideo(options);
rejectOld(new Error("stale"));
assert.equal((await retry).error, "stale");
const joined = renderThumbnail(options);
assert.equal(attempts, 4, "a stale failure evicted the newer bundle");
finish("fresh");
assert.deepEqual((await Promise.all([current, joined])).map(job => job.status), ["done", "done"]);
console.log("cold bundle verified");
