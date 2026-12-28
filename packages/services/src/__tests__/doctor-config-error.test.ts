import { expect, test } from "bun:test";
import { spawnSync } from "node:child_process";
import { mkdirSync, mkdtempSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";

test("doctor reports a parse failure even after another check cached defaults", () => {
  const home = mkdtempSync(join(tmpdir(), "doctor-config-"));
  mkdirSync(join(home, ".golems"));
  const preload = join(home, "offline.ts");
  writeFileSync(preload, "globalThis.fetch = async () => new Response('{}', {status: 503});");
  function row(yaml: string) {
    writeFileSync(join(home, ".golems/config.yaml"), yaml);
    const result = spawnSync(process.execPath, ["--no-env-file", "--preload", preload, join(import.meta.dir, "../doctor.ts")],
      { env: { HOME: home, PATH: home, TMPDIR: home, NODE_ENV: "test" }, encoding: "utf8" });
    return result.stdout.split("\n").find(line => line.startsWith("Seat registry"));
  }
  expect(row("{}")).toContain("PASS");
  expect(row("seatRegistry: [")).toMatch(/FAIL.*parse.*config\.yaml/i);
}, 30_000);
