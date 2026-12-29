import { expect, it } from "bun:test";
import { mkdtempSync, readFileSync, rmSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { testBun } from "../../../shared/src/test-bun";

function run(type: string, mode: "missing" | "measured" | "unwritable" = "missing") {
  const dir = mkdtempSync(join(tmpdir(), "dataviz-"));
  try {
    const path = join(dir, "metrics.json");
    if (mode !== "missing") {
      writeFileSync(path, JSON.stringify({ schema_version: 1, stores: { state: "measured" } }));
    }
    const output = mode === "unwritable" ? dir : join(dir, "chart.svg");
    const proc = Bun.spawnSync([...testBun, join(import.meta.dir, "../../scripts/dataviz.ts"),
      type, "--svg-only", "--output", output, "--output-dir", dir], {
      env: { HOME: dir, BRAINLAYER_OBSERVABILITY_PATH: path },
    });
    return {
      code: proc.exitCode, out: proc.stdout.toString(), err: proc.stderr.toString(),
      svg: mode === "measured" ? readFileSync(output, "utf8") : "",
    };
  } finally {
    rmSync(dir, { recursive: true, force: true });
  }
}

it("B22 fails unknown types without announcing completion", () => {
  const result = run("unknown");
  expect(result.err).toContain("Unknown type: unknown");
  expect(result.code).toBe(1);
  expect(result.out).not.toContain("Done!");
}, 30000);

it("B22 reports missing data and write failures", () => {
  for (const mode of ["missing", "unwritable"] as const) {
    const result = run("all", mode);
    expect(result.err).toContain(mode === "missing" ? "brain data unavailable" : "Error generating brain");
    expect(result.code).toBe(1);
    expect(result.out).not.toContain("Done!");
  }
}, 30000);

it("B22 announces completion after writing a chart", () => {
  const result = run("brain", "measured");
  expect(result.code).toBe(0);
  expect(result.svg).toContain("<svg");
  expect(result.out).toContain("Done!");
}, 30000);
