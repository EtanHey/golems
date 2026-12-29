import { expect, test } from "bun:test";
import { mkdtemp, readFile, rmdir, unlink, writeFile } from "node:fs/promises";
import { existsSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { installSkill } from "../install";

test("retry downloads the skill after a first file failure", async () => {
  const commandsDir = await mkdtemp(join(tmpdir(), "skill-retry-"));
  const folder = join(commandsDir, "sample");
  const manifest = join(folder, "SKILL.md");
  const original = globalThis.fetch;
  let available = false;
  const download_url = "https://example.invalid/SKILL.md";
  globalThis.fetch = (async (url: string) => {
    if (url === download_url) {
      return available ? new Response("installed") : new Response(null, { status: 503 });
    }
    return Response.json([{
      name: "SKILL.md", type: "file", path: "skills/golem-powers/sample/SKILL.md", download_url,
    }]);
  }) as unknown as typeof fetch;
  try {
    await expect(installSkill("sample", { commandsDir })).rejects.toThrow("503");
    available = true;
    expect((await installSkill("sample", { commandsDir })).installed).toBe(true);
    expect(await readFile(manifest, "utf8")).toBe("installed");

    available = false;
    await writeFile(manifest, "local");
    await expect(installSkill("sample", { commandsDir, force: true })).rejects.toThrow("503");
    expect(await readFile(manifest, "utf8")).toBe("local");
    await unlink(manifest);
    await expect(installSkill("sample", { commandsDir, force: true })).rejects.toThrow("503");
    expect(existsSync(folder)).toBe(true);
  } finally {
    globalThis.fetch = original;
    if (existsSync(manifest)) await unlink(manifest);
    if (existsSync(folder)) await rmdir(folder);
    await rmdir(commandsDir);
  }
});
