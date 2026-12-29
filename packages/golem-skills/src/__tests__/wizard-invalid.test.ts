import { expect, test } from "bun:test";
import { spawnSync } from "node:child_process";
import { mkdirSync, mkdtempSync, readFileSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";

test("wizard preserves invalid settings and explains the file error before setup", () => {
  const home = mkdtempSync(join(tmpdir(), "wizard-"));
  mkdirSync(join(home, ".golems"));
  const path = join(home, ".golems/config.json");
  function run(raw: string) {
    writeFileSync(path, raw);
    const result = spawnSync(process.execPath, ["--no-env-file", join(import.meta.dir, "../index.ts"), "wizard"],
      { env: { HOME: home, PATH: home, TMPDIR: home }, input: "s\n", encoding: "utf8" });
    expect(readFileSync(path, "utf8")).toBe(raw);
    return result;
  }
  expect(run("{}").stdout).toContain("Keeping current configuration");
  for (const raw of ['{"tools": {},}\n', "null", "[]"]) {
    const result = run(raw);
    expect(result.stderr).toMatch(/config\.json.*JSON/i);
    expect(result.status).toBe(1);
    expect(result.stdout).not.toContain("Detecting installed");
  }
}, 30_000);
