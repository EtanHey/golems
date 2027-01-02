import { describe, expect, test } from "bun:test";
import { readFile } from "node:fs/promises";
import { join } from "node:path";

const REPO_ROOT = join(import.meta.dir, "..", "..", "..", "..");
const MIGRATE_SCRIPT = join(
  REPO_ROOT,
  "skills",
  "golem-powers",
  "claude-desktop-research",
  "scripts",
  "migrate-obsidian-to-drive.sh",
);
const MIGRATE_WORKFLOW = join(
  REPO_ROOT,
  "skills",
  "golem-powers",
  "claude-desktop-research",
  "workflows",
  "migrate.md",
);

describe("claude web drive refactor", () => {
  test("migration assets exist", async () => {
    expect(await readFile(MIGRATE_SCRIPT, "utf8")).toContain("migrate_obsidian_to_drive.py");
    expect(await readFile(MIGRATE_WORKFLOW, "utf8")).toContain("migrate-obsidian-to-drive.sh");
  });
});
