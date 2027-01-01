import { describe, expect, test } from "bun:test";
import { readFile } from "node:fs/promises";
import { join } from "node:path";

const REPO_ROOT = join(import.meta.dir, "..", "..", "..", "..");
const SCRIPT = join(
  REPO_ROOT,
  "skills",
  "golem-powers",
  "gemini-research",
  "scripts",
  "drive-sync.sh",
);

describe("gemini drive sync", () => {
  test("drive sync script exists", async () => {
    const content = await readFile(SCRIPT, "utf8");
    expect(content).toContain("drive_sync.py");
  });
});
