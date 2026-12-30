import { expect, it } from "bun:test";
import { join } from "node:path";
import { mkdtempSync, readFileSync, rmdirSync, unlinkSync } from "node:fs";
import { testBun } from "../../../shared/src/test-bun";

it("shares a cold bundle across renders and retries after a failed bundle", () => {
  const child = Bun.spawnSync([...testBun, join(import.meta.dir, "helpers/render-cold.ts")], {
    env: { PATH: process.env.PATH },
  });
  expect(child.exitCode, child.stderr.toString()).toBe(0);
  expect(child.stdout.toString()).toContain("cold bundle verified");
}, 30000);

it("matches GIF and PNG filenames to the actual codec and MIME type", () => {
  const child = Bun.spawnSync([...testBun, join(import.meta.dir, "helpers/render-files.ts"), "formats"], {
    env: { PATH: process.env.PATH },
  });
  expect(child.exitCode, child.stderr.toString()).toBe(0);
  expect(child.stdout.toString()).toContain("formats verified");
}, 30000);

it("preserves each clip across overlapping plans in the same directory", () => {
  const child = Bun.spawnSync([...testBun, join(import.meta.dir, "helpers/render-files.ts")], {
    env: { PATH: process.env.PATH },
  });
  expect(child.exitCode, child.stderr.toString()).toBe(0);
  expect(child.stdout.toString()).toContain("files verified");
}, 30000);

it("returns video and still bytes without a supplied destination", () => {
  const cwd = mkdtempSync(join(import.meta.dir, "demo-"));
  const child = Bun.spawnSync([...testBun, join(import.meta.dir, "helpers/render-output.ts")], {
    cwd,
    env: { PATH: process.env.PATH },
  });
  const log = child.stdout.toString();
  const file = log.match(/remotion: (out\/remotion-[\da-f-]+\.mp4) /)?.[1];
  try {
    expect(child.exitCode, child.stderr.toString()).toBe(0);
    expect(log).toContain("outputs verified");
    expect(file).toBeDefined();
    expect(readFileSync(join(cwd, file!), "utf8")).toBe("movie");
  } finally {
    if (file) {
      unlinkSync(join(cwd, file));
      rmdirSync(join(cwd, "out"));
    }
    rmdirSync(cwd);
  }
}, 30000);

it("tracks video progress, still completion, errors and bundle reuse", () => {
  const child = Bun.spawnSync([...testBun, join(import.meta.dir, "helpers/render-lifecycle.ts")], {
    env: { PATH: process.env.PATH },
  });
  expect(child.exitCode, child.stderr.toString()).toBe(0);
  expect(child.stdout.toString()).toContain("jobs verified");
}, 30000);
