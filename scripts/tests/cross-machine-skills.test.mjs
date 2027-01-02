import { expect, test } from "bun:test";
import { readFileSync } from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";

// XM-SKILLS (2026-10-28): the cross-machine delegation text lives once, in
// agent-routing/references/cross-machine.md; dispatching skills only point to it.
const here = path.dirname(fileURLToPath(import.meta.url));
const gp = path.join(here, "..", "..", "skills", "golem-powers");
const read = (...p) => readFileSync(path.join(gp, ...p), "utf8");
const ref = read("agent-routing", "references", "cross-machine.md");

test("reference leaks no private path and claims no unproven nightly parity", () => {
  expect(ref).not.toContain("docs.local");
  expect(ref).not.toContain("same T3 nightly");
});

test("reference restates no model names", () => {
  expect(ref).not.toMatch(/gpt-|claude-|sonnet|opus|codex-worker/i);
});

test("pointer skills link the reference", () => {
  for (const f of [
    ["agent-routing", "SKILL.md"],
    ["agent-routing", "references", "t3-native.md"],
    ["large-plan", "SKILL.md"],
    ["pr-loop", "SKILL.md"],
    ["qa-video", "SKILL.md"],
    ["orc", "SKILL.md"],
    ["collab-monitor", "SKILL.md"],
  ]) {
    expect(read(...f)).toContain("cross-machine.md");
  }
});
