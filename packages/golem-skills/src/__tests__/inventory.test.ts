import { testBun } from "@golems/shared/test-bun";
import { afterEach, beforeEach, expect, test, setDefaultTimeout } from "bun:test";
import { mkdir, mkdtemp, readFile, rm, symlink, writeFile } from "node:fs/promises";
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
  const catalog = join(home, "catalog.js");
  await writeFile(catalog, `
    // Keep this wizard fixture independent of desktop apps on the host.
    Object.defineProperty(process, "platform", { value: "linux" });
    globalThis.fetch = async (url) => {
      if (url.includes("/git/trees/")) {
        const tree = ["coach", "pr-loop", "unslop"].map(name => ({
          path: name + "/SKILL.md", type: "blob",
        }));
        return Response.json({ tree });
      }
      if (url.endsWith("/unslop")) {
        return Response.json([{
          type: "file", path: "skills/golem-powers/unslop/SKILL.md",
          download_url: "https://example.test/SKILL.md",
        }]);
      }
      return new Response("# Installed");
    };
  `);
  const proc = Bun.spawn([...testBun, "--preload", catalog, cli, "wizard"], {
    env: { HOME: home, PATH: home + ":/usr/bin:/bin" },
    stdin: "pipe",
    stdout: "pipe",
    stderr: "pipe",
  });
  const stderr = new Response(proc.stderr).text();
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
    return { output, stderr: await stderr };
  } finally {
    proc.stdin.end();
    if (proc.exitCode === null) proc.kill();
  }
}

test("wizard counts linked skills and recommends their required servers", async () => {
  const { output } = await wizard([
    ["Where is your workspace root?", home],
    ["Enter numbers to enable", ""],
    ["Choice [s]", "s"],
  ]);
  expect(output).toContain("google-calendar (needed by coach)");
  expect(output).toMatch(/Skills:\s+1 installed/);
});

test("browse marks only installed skills and refreshes after a selection", async () => {
  const { output } = await wizard([
    ["Where is your workspace root?", home],
    ["Enter numbers to enable", ""],
    ["Choice [s]", "b"],
    ["Enter skill names to install", "unslop"],
  ]);
  expect(output).toContain("coach [installed]");
  expect(output).not.toContain("pr-loop [installed]");
  expect(output).toContain("unslop: installed");
  expect(output).toMatch(/Skills:\s+2 installed/);
});

test("browse reports a file conflict without claiming the skill is installed", async () => {
  const file = join(skills, "pr-loop");
  const bytes = Buffer.from([0, 255, 1, 2]);
  await writeFile(file, bytes);
  const { output, stderr } = await wizard([
    ["Where is your workspace root?", home],
    ["Enter numbers to enable", ""],
    ["Choice [s]", "b"],
    ["Enter skill names to install", "pr-loop"],
  ]);
  expect(output).not.toContain("pr-loop [installed]");
  expect(output).not.toContain("pr-loop: already installed");
  expect(output).not.toContain("pr-loop: installed");
  expect(stderr).toContain("pr-loop: failed");
  expect(stderr).toContain(file);
  expect(stderr).toMatch(/move .*file/i);
  expect(output).toContain("1 skill(s) failed to install: pr-loop");
  expect(output).toMatch(/Skills:\s+1 installed/);
  expect(await readFile(file)).toEqual(bytes);
});
