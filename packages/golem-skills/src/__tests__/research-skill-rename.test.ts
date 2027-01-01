import { describe, expect, test } from "bun:test";
import { existsSync } from "node:fs";
import { join } from "node:path";

const REPO_ROOT = join(import.meta.dir, "..", "..", "..", "..");
const RETIRED_RESEARCH_SKILLS = [
  "notebooklm-research",
  "research",
  "research-ab-test",
  "claude-web-research",
];

describe("research skill rename", () => {
  test("retired research aliases are inactive", () => {
    for (const skillName of RETIRED_RESEARCH_SKILLS) {
      expect(existsSync(join(REPO_ROOT, "skills", "golem-powers", skillName))).toBe(
        false,
      );
    }
  });
});
