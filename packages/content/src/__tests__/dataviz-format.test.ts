import { expect, it } from "bun:test";
import { mkdtempSync, rmSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { testBun } from "../../../shared/src/test-bun";
import { handleRequest } from "../http-service";

function render(format?: string) {
  return handleRequest(new Request("http://localhost/api/dataviz/render", {
    method: "POST",
    body: JSON.stringify({ type: "brain", format }),
  }));
}

it("B19 matches PNG dimensions to the requested layout", async () => {
  const dir = mkdtempSync(join(tmpdir(), "chart-format-"));
  const previous = process.env.BRAINLAYER_OBSERVABILITY_PATH;
  try {
    const path = join(dir, "metrics.json");
    writeFileSync(path, JSON.stringify({
      schema_version: 1, window_hours: 1,
      stores: { state: "measured", total_chunks: 3, in_window: {
        count: 2, by_hour: [{ hour: "2026-01-01T01:00:00Z", count: 2 }],
      } },
    }));
    process.env.BRAINLAYER_OBSERVABILITY_PATH = path;
    for (const [format, width, height] of [
      [undefined, 1200, 627], ["linkedin", 1200, 627],
      ["instagram", 1080, 1080], ["story", 1080, 1920],
    ] as const) {
      const res = await render(format);
      expect(res.status).toBe(200);
      const data = await res.json() as { imageBase64: string; format: string };
      const png = Buffer.from(data.imageBase64, "base64");
      expect(data.format).toBe(format ?? "linkedin");
      expect(png.toString("ascii", 1, 4)).toBe("PNG");
      expect([png.readUInt32BE(16), png.readUInt32BE(20)]).toEqual([width, height]);
    }
  } finally {
    if (previous === undefined) delete process.env.BRAINLAYER_OBSERVABILITY_PATH;
    else process.env.BRAINLAYER_OBSERVABILITY_PATH = previous;
    rmSync(dir, { recursive: true, force: true });
  }
}, 30000);

it("B19 rejects unknown layouts before fetching data", async () => {
  const previous = process.env.BRAINLAYER_OBSERVABILITY_PATH;
  process.env.BRAINLAYER_OBSERVABILITY_PATH = import.meta.path + ".missing";
  try {
    expect((await render("poster")).status).toBe(400);
  } finally {
    if (previous === undefined) delete process.env.BRAINLAYER_OBSERVABILITY_PATH;
    else process.env.BRAINLAYER_OBSERVABILITY_PATH = previous;
  }
});

it("B19 rejects an unknown CLI layout", () => {
  const dir = mkdtempSync(join(tmpdir(), "chart-cli-"));
  try {
    const result = Bun.spawnSync([...testBun, join(import.meta.dir, "../../scripts/dataviz.ts"),
      "brain", "--format", "poster", "--output-dir", dir], { env: { HOME: dir } });
    expect(result.exitCode).toBe(1);
    expect(result.stderr.toString()).toContain("Unknown format: poster");
  } finally {
    rmSync(dir, { recursive: true, force: true });
  }
}, 30000);
