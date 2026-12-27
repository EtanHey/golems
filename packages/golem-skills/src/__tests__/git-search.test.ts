import { testBun } from "@golems/shared/test-bun";
import { expect, test } from "bun:test";
import { mkdtemp, rm, writeFile } from "node:fs/promises";
import { tmpdir } from "node:os";
import { join } from "node:path";

const root = join(import.meta.dir, "../../../..");
for (const file of [
  "./packages/services/src/__tests__/no-night-shift.test.ts",
  "./packages/golem-skills/src/__tests__/golems-bin.test.ts",
]) {
  test(`repository search reports Git failures in ${file}`, async () => {
    const bin = await mkdtemp(join(tmpdir(), "grep-failure-"));
    try {
      for (const stop of ["exit 128", "kill -HUP $$"]) {
        await writeFile(join(bin, "git"), `#!/bin/sh\necho search-unavailable >&2\n${stop}\n`, {
          mode: 0o755,
        });
        const [bun, ...flags] = testBun;
        const check = Bun.spawnSync([bun, "test", ...flags, file, "-t", "no runnable code|every quoted"], {
          cwd: root, env: { PATH: bin, HOME: bin },
        });
        expect(check.exitCode).toBe(1);
        expect(check.stderr.toString()).toContain("search-unavailable");
      }
    } finally {
      await rm(bin, { recursive: true, force: true });
    }
  }, 30_000);
}
