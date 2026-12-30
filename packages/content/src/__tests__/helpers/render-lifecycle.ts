import { mock } from "bun:test";
import assert from "node:assert/strict";

let bundles = 0;
mock.module("@remotion/bundler", () => ({ bundle: async () => {
  bundles++;
  return "fixture";
} }));
mock.module("@remotion/renderer", () => ({
  selectComposition: async ({ id }: { id: string }) => ({ id }),
  renderMedia: async ({ onProgress, codec, everyNthFrame }: {
    onProgress: (value: { progress: number }) => void; codec: string; everyNthFrame: number;
  }) => {
    assert.equal(codec, "gif");
    assert.equal(everyNthFrame, 2);
    onProgress({ progress: 0.426 });
  },
  renderStill: async ({ frame, imageFormat }: { frame: number; imageFormat: string }) => {
    if (frame === -1) throw new Error("Bad frame");
    assert.equal(frame, 60);
    assert.equal(imageFormat, "png");
  },
}));

const { renderVideo, renderThumbnail, getJob, listJobs, clearBundleCache } = await import("../../render");
const events: number[] = [];
const pending = renderVideo({
  compositionId: "Clip", outputPath: "clip.gif", format: "gif",
  onProgress(percent) {
    const job = listJobs()[0];
    assert.equal(job.status, "rendering");
    assert.equal(job.progress, percent);
    events.push(percent);
  },
});
assert.equal(listJobs()[0].status, "bundling");
const clip = await pending;
assert.deepEqual(events, [43]);
const still = await renderThumbnail({ compositionId: "Still", outputPath: "still.png" });
assert.equal(bundles, 1);
for (const [job, output] of [[clip, "clip.gif"], [still, "still.png"]] as const) {
  assert.equal(getJob(job.id), job);
  assert.equal(job.status, "done");
  assert.equal(job.progress, 100);
  assert.equal(job.outputPath, output);
  assert.ok(job.completedAt);
}
clearBundleCache();
const failed = await renderThumbnail({ compositionId: "Still", outputPath: "bad.png", frame: -1 });
assert.equal(bundles, 2);
assert.equal(failed.status, "failed");
assert.equal(failed.error, "Bad frame");
assert.equal(failed.outputPath, undefined);
assert.ok(failed.completedAt);
console.log("jobs verified");
