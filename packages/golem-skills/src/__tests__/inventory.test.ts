import { testBun } from "@golems/shared/test-bun";
import { afterEach, beforeEach, expect, test, setDefaultTimeout } from "bun:test";
import { mkdir, mkdtemp, rm, symlink, writeFile } from "node:fs/promises";
import { tmpdir } from "node:os";
import { join } from "node:path";

setDefaultTimeout(20_000);

let home: string;
let skills: string;
beforeEach(async () => {
  home = await mkdtemp(join(tmpdir(), "wizard-inventory-"));
  skills = join(home, ".claude", "skills");
  await mkdir(skills, { recursive: true });
  await symlink(process.execPath, join(home, "claude"));
  await mkdir(join(home, "checkout"));
  await symlink(join(home, "checkout"), join(skills, "coach"));
  await writeFile(join(skills, "notes"), "");
  await writeFile(join(skills, "pr-loop"), "");
});

afterEach(async () => {
  await rm(home, { recursive: true, force: true });
});

async function wizard(answers: [string, string][]) {
  const cli = join(import.meta.dir, "..", "index.ts");
  const proc = Bun.spawn([...testBun, cli, "wizard"], {
    env: { HOME: home, PATH: home + ":/usr/bin:/bin" },
    stdin: "pipe",
    stdout: "pipe",
    stderr: "pipe",
  });
  let output = "";
  try {
    for await (const chunk of proc.stdout) {
      output += Buffer.from(chunk).toString();
      if (answers.length && output.includes(answers[0][0])) {
        proc.stdin.write(answers.shift()![1] + "\n");
        await proc.stdin.flush();
      }
    }
    expect(await proc.exited).toBe(0);
    expect(answers).toHaveLength(0);
    return output;
  } finally {
    proc.stdin.end();
    if (proc.exitCode === null) proc.kill();
  }
}

test("wizard counts linked skills and recommends their required servers", async () => {
  const output = await wizard([
    ["Where is your workspace root?", home],
    ["Enter numbers to enable", ""],
    ["Choice [s]", "s"],
  ]);
  expect(output).toContain("google-calendar (needed by coach)");
  expect(output).toMatch(/Skills:\s+1 installed/);
});
