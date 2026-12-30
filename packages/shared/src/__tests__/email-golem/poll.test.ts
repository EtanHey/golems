import { expect, test } from "bun:test";
import { testBun } from "../../test-bun";

test("poll drains the next page without rescoring the first batch", () => {
  const result = Bun.spawnSync([...testBun, import.meta.dir + "/poll.fixture.ts"], {
    env: { HOME: import.meta.path, STATE_BACKEND: "supabase", PATH: process.env.PATH },
    stdout: "pipe",
    stderr: "pipe",
  });
  if (result.exitCode) throw new Error(result.stderr.toString());
  const receipt = JSON.parse(result.stdout.toString().split("POLL=")[1]);
  expect(receipt.first).toBe(20);
  expect(receipt.scored).toEqual(Array.from({ length: 21 }, (_, i) => String(i)));
  expect(Date.parse(receipt.checkpoint)).toBeGreaterThan(Date.parse("2025-01-01T01:00:00Z"));
}, 15_000);
