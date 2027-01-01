import { expect, test } from "bun:test";
import { existsSync, readFileSync } from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";

const here = path.dirname(fileURLToPath(import.meta.url));
const root = path.join(here, "..", "..");
const skill = (name, file = "SKILL.md") =>
  path.join(root, "skills", "golem-powers", name, file);
const read = (p) => readFileSync(p, "utf8");

for (const name of ["large-plan", "agent-routing", "pr-loop"]) {
  test(`${name} ships trigger evals with both polarities`, () => {
    const file = skill(name, "evals/trigger-evals.json");
    expect(existsSync(file)).toBe(true);
    const evals = JSON.parse(read(file));
    expect(Array.isArray(evals)).toBe(true);
    expect(evals.length).toBeGreaterThanOrEqual(8);
    expect(evals.length).toBeLessThanOrEqual(12);
    for (const e of evals) {
      expect(Object.keys(e).sort()).toEqual(["note", "query", "should_trigger"]);
      expect(typeof e.query).toBe("string");
      expect(typeof e.should_trigger).toBe("boolean");
      expect(e.note.length).toBeGreaterThan(0);
    }
    expect(evals.filter((e) => e.should_trigger).length).toBeGreaterThanOrEqual(4);
    expect(evals.filter((e) => !e.should_trigger).length).toBeGreaterThanOrEqual(4);
  });
}

test("cross-skill negatives: each skill rejects a sibling's ordinary phrase", () => {
  const negatives = (name) =>
    JSON.parse(read(skill(name, "evals/trigger-evals.json")))
      .filter((e) => !e.should_trigger)
      .map((e) => e.query.toLowerCase());
  expect(negatives("large-plan").some((q) => q.includes("open a pr"))).toBe(true);
  expect(negatives("pr-loop").some((q) => q.includes("plan"))).toBe(true);
  expect(negatives("agent-routing").some((q) => q.includes("merge"))).toBe(true);
});

test("GitHub identity uses one plain model and harness line", () => {
  const text = read(skill("pr-loop", "references/github-identity.md"));
  expect(text).toContain("🤖 Generated with");
  expect(text).not.toContain("<!-- golem-id");
  expect(text).not.toMatch(/^— .* · /m);
});

test("commit trailers name each co-authoring model without seats", () => {
  const text = read(skill("pr-loop", "references/github-identity.md")).split("## Commit trailer")[1];
  expect(text).toContain("Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>");
  expect(text).toContain("Co-Authored-By: GPT-6.1 Sol <noreply@example.com>");
  expect(text).toContain("One trailer per co-authoring model");
  expect(text).toContain("live session");
  expect(text).toContain("No effort in the trailer");
  expect(text).not.toMatch(/<seat>|running <model>|seat-aware|brainlayerClaude/);
});
