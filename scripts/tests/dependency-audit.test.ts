import { expect, test } from "bun:test";
import { spawnSync } from "node:child_process";

type Step = { "working-directory"?: string; "continue-on-error"?: boolean; run: string };
const workflow = Bun.YAML.parse(
  await Bun.file(new URL("../../.github/workflows/security.yml", import.meta.url)).text(),
) as { jobs: { "bun-audit": { steps: Step[]; "continue-on-error"?: boolean } } };
const job = workflow.jobs["bun-audit"];
const root = new URL("../../", import.meta.url);

for (const [directory, lock, command] of [
  ["packages/content/remotion", "bun.lockb", "bun audit --audit-level=high"],
  ["scripts/hooks/firecrawl-mcp", "package-lock.json", "npm audit --package-lock-only --audit-level=high"],
] as const) {
  test(`audit blocks on ${directory}/${lock}`, () => {
    const step = job.steps.find((s) => s["working-directory"] === directory);
    if (!step) throw new Error(`Missing audit in ${directory}`);
    expect(job["continue-on-error"]).toBeFalsy();
    expect(step["continue-on-error"]).toBeFalsy();

    // Run the actual step with the runner's bash -e and no network access.
    const run = (cwd: URL, code: number) =>
      spawnSync("bash", ["-e", "-c", `
        bun() { echo bun "$@"; return ${code}; }
        npm() { echo npm "$@"; return ${code}; }
        ${step.run}
      `], { cwd, encoding: "utf8" });
    const local = new URL(directory, root);
    expect(run(local, 0)).toMatchObject({ status: 0, stdout: command + "\n" });
    expect(run(local, 1).status).toBe(1);
    // The root has neither standalone lock. Never accept an ancestor audit.
    expect(run(root, 0)).toMatchObject({ status: 1, stdout: "" });
  });
}
