import { expect, it } from "bun:test";
import { join } from "node:path";
import { testBun } from "../../../shared/src/test-bun";

it("tracks video progress, still completion, errors and bundle reuse", () => {
  const child = Bun.spawnSync([...testBun, join(import.meta.dir, "helpers/render-lifecycle.ts")], {
    env: { PATH: process.env.PATH },
  });
  expect(child.exitCode, child.stderr.toString()).toBe(0);
  expect(child.stdout.toString()).toContain("jobs verified");
}, 30000);
