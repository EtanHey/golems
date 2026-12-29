import { testBun } from "@golems/shared/test-bun";
import { afterEach, beforeEach, expect, test, setDefaultTimeout } from "bun:test";
import { appendFile, mkdir, mkdtemp, readFile, readdir, rm, stat, symlink, writeFile } from "node:fs/promises";
import { tmpdir } from "node:os";
import { join } from "node:path";

setDefaultTimeout(15_000);

let home: string;
let skills: string;
beforeEach(async () => {
  home = await mkdtemp(join(tmpdir(), "skills-batch-"));
  skills = join(home, ".claude", "skills");
  await mkdir(join(home, ".golems"));
  await writeFile(join(home, ".golems", "config.json"), JSON.stringify({
    reposPath: home, tools: {}, features: { proactiveNudges: false },
  }));
  await writeFile(join(home, "offline.js"), `
    globalThis.fetch = async (url) => {
      if (url.includes("/git/trees/")) {
        return Response.json({ tree: [{ type: "blob", path: "broken/SKILL.md" }] });
      }
      if (url.endsWith("/working")) {
        return Response.json([{
          type: "file", path: "skills/golem-powers/working/SKILL.md",
          download_url: "https://example.test/SKILL.md",
        }]);
      }
      if (url === "https://example.test/SKILL.md") return new Response("new");
      return new Response("Unavailable", { status: 503 });
    };
  `);
});

afterEach(async () => {
  await rm(home, { recursive: true, force: true });
});

function batch(...args: string[]) {
  const cli = join(import.meta.dir, "..", "index.ts");
  const proc = Bun.spawnSync(
    [...testBun, "--preload", join(home, "offline.js"), cli, ...args],
    { env: { HOME: home, PATH: "/usr/bin:/bin" } },
  );
  return {
    stdout: proc.stdout.toString(),
    stderr: proc.stderr.toString(),
    exitCode: proc.exitCode,
  };
}

test("a failed refresh prevents an up-to-date summary", async () => {
  await mkdir(join(skills, "broken"), { recursive: true });
  for (const args of [["update"], ["wizard", "--update"]]) {
    const { stdout, exitCode } = batch(...args);
    expect(stdout).toContain("No changes detected.");
    expect(stdout).toContain("broken: failed (GitHub API error: 503)");
    expect(stdout).not.toContain("Everything is up to date.");
    expect(stdout.split("=== Summary ===")[1]).toContain("Skills: 1 failed");
    expect(exitCode).toBe(1);
  }
});

test("skills update exits with failure after reporting the batch", async () => {
  await mkdir(join(skills, "broken"), { recursive: true });
  const { stdout, exitCode } = batch("skills", "update");
  expect(stdout).toContain("Failed 1 skills.");
  expect(exitCode).toBe(1);
});

test("both update commands refresh remote skills and skip links in a mixed batch", async () => {
  await mkdir(join(skills, "broken"), { recursive: true });
  await mkdir(join(skills, "working"));
  await mkdir(join(home, "checkout"));
  await symlink(join(home, "checkout"), join(skills, "linked"));
  const file = join(skills, "working", "SKILL.md");
  for (const args of [["skills", "update"], ["update"]]) {
    await writeFile(file, "old");
    const { stdout, exitCode } = batch(...args);
    expect(await readFile(file, "utf8")).toBe("new");
    expect(stdout).toContain("working: updated");
    expect(stdout).toContain("broken: failed");
    expect(stdout).toContain("linked: skipped-local");
    expect(stdout).toContain("Updated 1 skills; skipped 1 local.");
    expect(stdout).toContain("Failed 1 skills.");
    expect(exitCode).toBe(1);
  }
});

test("install all exits with failure after reporting the batch", () => {
  const { stdout, stderr, exitCode } = batch("skills", "install", "--all");
  expect(stderr).toContain("broken: failed (GitHub API error: 503)");
  expect(stdout).toContain("0 installed, 0 skipped, 1 failed.");
  expect(exitCode).toBe(1);
});

test("install all retries a failed second download and installs the executable", async () => {
  const preload = join(home, "offline.js");
  await writeFile(preload, `
    let available = false;
    globalThis.fetch = async (url) => {
      if (url.includes("/git/trees/")) {
        return Response.json({ tree: [{ type: "blob", path: "sample/SKILL.md" }] });
      }
      if (url.endsWith("/sample")) {
        return Response.json(["SKILL.md", "scripts/run.sh"].map(file => ({
          type: "file", path: "skills/golem-powers/sample/" + file,
          download_url: "https://example.invalid/" + file,
        })));
      }
      if (url.endsWith("/SKILL.md")) return new Response("guide");
      if (available && url.endsWith("/run.sh")) return new Response("#!/bin/sh");
      return new Response(null, { status: 503 });
    };
  `);
  const args = ["skills", "install", "--all"];
  const failure = batch(...args);
  expect(failure.exitCode).toBe(1);
  expect(failure.stderr).toContain("sample: failed (Failed to download file: 503)");
  expect(failure.stdout).toContain("0 installed, 0 skipped, 1 failed.");
  await appendFile(preload, "available = true;");
  const retry = batch(...args);
  expect(retry.exitCode).toBe(0);
  expect(retry.stdout).toContain("1 installed, 0 skipped, 0 failed.");
  expect(await readdir(skills)).toEqual(["sample"]);
  expect(await readFile(join(skills, "sample/SKILL.md"), "utf8")).toBe("guide");
  const script = join(skills, "sample/scripts/run.sh");
  expect(await readFile(script, "utf8")).toBe("#!/bin/sh");
  expect((await stat(script)).mode & 0o777).toBe(0o755);
  expect(batch(...args).stdout).toContain("0 installed, 1 skipped, 0 failed.");
});

test("without directory exchange a refresh installs the new version", async () => {
  await appendFile(join(home, "offline.js"),
    'Object.defineProperty(process, "platform", { value: "freebsd" });');
  await mkdir(join(skills, "working"), { recursive: true });
  const manifest = join(skills, "working/SKILL.md");
  for (const args of [["skills", "install", "working", "--force"], ["skills", "update"]]) {
    await writeFile(manifest, "old");
    const { stderr, exitCode } = batch(...args);
    expect(stderr).toBe("");
    expect(exitCode).toBe(0);
    expect(await readFile(manifest, "utf8")).toBe("new");
    expect(await readdir(skills)).toEqual(["working"]);
  }
});

test("a kill between the two moves is repaired by an ordinary install", async () => {
  const preload = join(home, "offline.js");
  const offline = await readFile(preload, "utf8");
  await appendFile(preload, `
    Object.defineProperty(process, "platform", { value: "freebsd" });
    const fs = require("node:fs/promises");
    const move = fs.rename;
    fs.rename = async (from, to) => {
      await move(from, to);
      process.kill(process.pid, "SIGKILL");
    };
  `);
  await mkdir(join(skills, "working"), { recursive: true });
  await writeFile(join(skills, "working/SKILL.md"), "old");
  expect(batch("skills", "install", "working", "--force").exitCode).not.toBe(0);
  const [hidden, ...others] = await readdir(skills);
  expect(others).toEqual([]);
  expect(await readFile(join(skills, String(hidden), "old/SKILL.md"), "utf8")).toBe("old");
  expect(batch("skills", "list", "--installed").stdout).not.toContain("golems-install");

  await writeFile(preload, offline);
  expect(batch("skills", "install", "working").exitCode).toBe(0);
  expect(await readFile(join(skills, "working/SKILL.md"), "utf8")).toBe("new");
  expect(batch("skills", "list", "--installed").stdout).toContain("Installed skills (1)");
});

for (const args of [["skills", "list", "--installed"], ["skills", "update"], ["update"]]) {
  test(`${args.join(" ")} reports an unreadable skills root`, async () => {
    await mkdir(join(home, ".claude"));
    await writeFile(skills, "existing file");
    const { stdout, stderr, exitCode } = batch(...args);
    expect(stderr).toContain("ENOTDIR");
    expect(stderr).toContain(skills);
    expect(stdout).not.toContain("No skills installed");
    expect(stdout).not.toContain("Everything is up to date.");
    expect(exitCode).toBe(1);
  });
}
