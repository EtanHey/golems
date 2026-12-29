import { describe, test, expect, beforeEach, afterEach, mock, spyOn } from "bun:test";
import * as fs from "node:fs/promises";
import { mkdtemp, rm, mkdir, symlink } from "node:fs/promises";
import { tmpdir } from "node:os";
import { basename, join } from "node:path";
import {
  listInstalledSkillEntries,
  listInstalledSkills,
  listRemoteSkills,
} from "../list";
import { refreshSkills } from "../update";

describe("list module", () => {
  let tmpDir: string;
  let commandsDir: string;
  let originalFetch: typeof global.fetch;

  beforeEach(async () => {
    tmpDir = await mkdtemp(join(tmpdir(), "golem-list-test-"));
    commandsDir = join(tmpDir, "commands");
    await mkdir(commandsDir, { recursive: true });
    originalFetch = global.fetch;
  });

  afterEach(async () => {
    await rm(tmpDir, { recursive: true, force: true });
    global.fetch = originalFetch;
  });

  describe("listInstalledSkills()", () => {
    test("returns empty array when commands dir is empty", async () => {
      const skills = await listInstalledSkills(commandsDir);
      expect(skills).toEqual([]);
    });

    test("returns skill names for each subdirectory", async () => {
      await mkdir(join(commandsDir, "cmux"));
      await mkdir(join(commandsDir, "pr-loop"));
      await mkdir(join(commandsDir, "skill-creator"));

      const skills = await listInstalledSkills(commandsDir);
      expect(skills.sort()).toEqual(["cmux", "pr-loop", "skill-creator"]);
    });

    test("returns empty array when commands dir does not exist", async () => {
      const skills = await listInstalledSkills(join(tmpDir, "nonexistent"));
      expect(skills).toEqual([]);
    });

    test("a similarly named skill is not a staging directory", async () => {
      await mkdir(join(commandsDir, ".golems-install-notes"));
      expect(await listInstalledSkills(commandsDir)).toEqual([".golems-install-notes"]);
    });

    test("refreshes the surviving skill when a later entry vanishes", async () => {
      await mkdir(join(commandsDir, "alpha"));
      await mkdir(join(commandsDir, "bravo"));
      const inspect = fs.lstat;
      let first = "";
      const stat = spyOn(fs, "lstat").mockImplementationOnce(async (path) => {
        first = basename(String(path));
        await fs.rmdir(join(commandsDir, first === "alpha" ? "bravo" : "alpha"));
        return inspect(path);
      });
      let entries;
      try {
        entries = await listInstalledSkillEntries(commandsDir);
        expect(stat).toHaveBeenCalledTimes(2);
      } finally {
        stat.mockRestore();
      }
      expect(entries).toEqual([{ name: first, source: "github" }]);
      global.fetch = (async (url: string) => url === "https://example.invalid/file"
        ? new Response("new")
        : Response.json([{
          path: `skills/golem-powers/${first}/SKILL.md`, type: "file",
          download_url: "https://example.invalid/file",
        }])) as unknown as typeof fetch;
      expect((await refreshSkills(entries, commandsDir)).skillsUpdated).toBe(1);
      expect(await fs.readFile(join(commandsDir, first, "SKILL.md"), "utf8")).toBe("new");
    });

    test("does not turn a root permission error into an empty inventory", async () => {
      const denied = Object.assign(new Error("EACCES: skills"), { code: "EACCES" });
      const read = spyOn(fs, "readdir").mockRejectedValueOnce(denied);
      try {
        await expect(listInstalledSkills(commandsDir)).rejects.toBe(denied);
      } finally {
        read.mockRestore();
      }
    });

    test("does not hide permission errors inspecting an entry", async () => {
      await mkdir(join(commandsDir, "alpha"));
      const denied = Object.assign(new Error("EACCES: alpha"), { code: "EACCES" });
      const stat = spyOn(fs, "lstat").mockRejectedValueOnce(denied);
      try {
        await expect(listInstalledSkills(commandsDir)).rejects.toBe(denied);
      } finally {
        stat.mockRestore();
      }
    });

    test("classifies symlinked skill directories as local", async () => {
      const checkoutSkill = join(tmpDir, "checkout", "local-skill");
      await mkdir(join(commandsDir, "remote-skill"));
      await mkdir(checkoutSkill, { recursive: true });
      await symlink(checkoutSkill, join(commandsDir, "local-skill"));

      const entries = await listInstalledSkillEntries(commandsDir);

      expect(entries.sort((a, b) => a.name.localeCompare(b.name))).toEqual([
        { name: "local-skill", source: "local" },
        { name: "remote-skill", source: "github" },
      ]);
    });
  });

  describe("listRemoteSkills()", () => {
    test("returns skill names from GitHub API", async () => {
      global.fetch = mock(
        async () =>
          new Response(
            JSON.stringify({
              sha: "t",
              truncated: false,
              tree: [
                { path: "cmux-agents", type: "tree" },
                { path: "cmux-agents/SKILL.md", type: "blob" },
                { path: "pr-loop", type: "tree" },
                { path: "pr-loop/SKILL.md", type: "blob" },
                { path: "pr-loop-workspace", type: "tree" },
                { path: "pr-loop-workspace/notes.md", type: "blob" },
                { path: "README.md", type: "blob" },
              ],
            }),
            { status: 200 },
          ),
      ) as typeof fetch;

      const skills = await listRemoteSkills();
      expect(skills).toEqual(["cmux-agents", "pr-loop"]);
    });
  });
});
