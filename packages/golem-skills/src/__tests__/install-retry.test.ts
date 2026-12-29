import { afterEach, beforeEach, describe, expect, spyOn, test } from "bun:test";
import * as fs from "node:fs/promises";
import { mkdtemp, readFile, rmdir, unlink, writeFile } from "node:fs/promises";
import { existsSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { installSkill } from "../install";
import { listInstalledSkills } from "../list";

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

describe("publishing a multi-file skill", () => {
  let root: string;
  let commandsDir: string;
  let folder: string;
  let manifest: string;
  let script: string;
  let original: typeof fetch;

  beforeEach(async () => {
    original = globalThis.fetch;
    root = await mkdtemp(join(tmpdir(), "skill-publish-"));
    commandsDir = join(root, "skills");
    await fs.mkdir(commandsDir);
    folder = join(commandsDir, "sample");
    manifest = join(folder, "SKILL.md");
    script = join(folder, "scripts/run.sh");
  });

  afterEach(async () => {
    globalThis.fetch = original;
    await fs.rm(root, { recursive: true, force: true });
  });

  function serve(version: string, second?: () => Promise<Response>) {
    globalThis.fetch = (async (url: string) => {
      if (url.endsWith("/sample")) {
        return Response.json(["SKILL.md", "scripts/run.sh"].map(file => ({
          type: "file", path: "skills/golem-powers/sample/" + file,
          download_url: "https://example.invalid/" + file,
        })));
      }
      if (url.endsWith("/SKILL.md")) return new Response(version + " guide");
      if (url.endsWith("/run.sh")) return second ? second() : new Response(version + " script");
      throw new Error("Unexpected download");
    }) as unknown as typeof fetch;
  }

  async function seed() {
    await fs.mkdir(join(folder, "scripts"), { recursive: true });
    await writeFile(manifest, "old guide");
    await writeFile(script, "old script");
    await fs.chmod(script, 0o751);
    await writeFile(join(folder, "notes"), Buffer.from([0, 255, 17]));
    await fs.symlink("notes", join(folder, "alias"));
  }

  async function checkTree(version: string, mode = 0o755) {
    expect(await readFile(manifest, "utf8")).toBe(version + " guide");
    expect(await readFile(script, "utf8")).toBe(version + " script");
    expect((await fs.stat(script)).mode & 0o777).toBe(mode);
    expect(await fs.readdir(commandsDir)).toEqual(["sample"]);
    expect(await fs.readdir(root)).toEqual(["skills"]);
  }

  async function checkLocalFiles() {
    expect((await fs.readdir(folder)).sort()).toEqual(["SKILL.md", "alias", "notes", "scripts"]);
    expect(await readFile(join(folder, "notes"))).toEqual(Buffer.from([0, 255, 17]));
    expect(await fs.readlink(join(folder, "alias"))).toBe("notes");
  }

  test("ordinary retry installs both files after the script download fails", async () => {
    serve("new", async () => new Response(null, { status: 503 }));
    await expect(installSkill("sample", { commandsDir })).rejects.toThrow("503");
    const leftovers = await fs.readdir(commandsDir);
    serve("new");
    expect(await installSkill("sample", { commandsDir })).toMatchObject({
      installed: true, skipped: false, filesWritten: 2,
    });
    expect(leftovers).toEqual([]);
    await checkTree("new");
    serve("unwanted");
    expect(await installSkill("sample", { commandsDir })).toMatchObject({
      installed: false, skipped: true, filesWritten: 0,
    });
    await checkTree("new");
  });

  test("a failed second download preserves the entire previous tree", async () => {
    await seed();
    serve("new", async () => new Response(null, { status: 503 }));
    await expect(installSkill("sample", { commandsDir, force: true })).rejects.toThrow("503");
    await checkTree("old", 0o751);
    await checkLocalFiles();
  });

  test("failed chmod leaves the previous refresh and no temporary files", async () => {
    await seed();
    serve("new");
    const chmod = spyOn(fs, "chmod").mockRejectedValueOnce(new Error("chmod failed"));
    try {
      await expect(installSkill("sample", { commandsDir, force: true })).rejects.toThrow("chmod failed");
    } finally {
      chmod.mockRestore();
    }
    await checkTree("old", 0o751);
    await checkLocalFiles();
  });

  test("refresh exposes the old version until both downloads finish", async () => {
    await seed();
    serve("new", async () => {
      expect(await listInstalledSkills(commandsDir)).toEqual(["sample"]);
      expect(await readFile(manifest, "utf8")).toBe("old guide");
      expect(await readFile(script, "utf8")).toBe("old script");
      return new Response("new script");
    });
    expect((await installSkill("sample", { commandsDir, force: true })).filesWritten).toBe(2);
    await checkTree("new");
    await checkLocalFiles();
  });

  test("an ordinary installer yields to a concurrent completed install", async () => {
    const waiting = Promise.withResolvers<void>();
    const release = Promise.withResolvers<void>();
    serve("slow", async () => {
      waiting.resolve();
      await release.promise;
      return new Response("slow script");
    });
    const slow = installSkill("sample", { commandsDir });
    await waiting.promise;
    const during = await listInstalledSkills(commandsDir);
    serve("winner");
    const winner = await installSkill("sample", { commandsDir }).finally(release.resolve);
    const late = await slow;
    expect(winner.installed).toBe(true);
    expect(late).toMatchObject({ installed: false, skipped: true, filesWritten: 0 });
    expect(during).toEqual([]);
    await checkTree("winner");
  });

  test("overlapping forced refreshes never combine two versions", async () => {
    await seed();
    const waiting = Promise.withResolvers<void>();
    const release = Promise.withResolvers<void>();
    serve("slow", async () => {
      waiting.resolve();
      await release.promise;
      return new Response("slow script");
    });
    const slow = installSkill("sample", { commandsDir, force: true });
    await waiting.promise;
    serve("winner");
    const winner = await installSkill("sample", { commandsDir, force: true }).finally(release.resolve);
    expect(winner.installed).toBe(true);
    await expect(slow).rejects.toThrow(/changed.*retry/i);
    await checkTree("winner");
    await checkLocalFiles();
  });

  test("a late winner at the rename boundary is skipped and staging stays private", async () => {
    serve("new");
    const publish = fs.rename;
    const rename = spyOn(fs, "rename").mockImplementationOnce(async (from, to) => {
      expect(await listInstalledSkills(commandsDir)).toEqual([]);
      await seed();
      return publish(from, to);
    });
    try {
      expect(await installSkill("sample", { commandsDir })).toMatchObject({
        installed: false, skipped: true, filesWritten: 0,
      });
      expect(rename).toHaveBeenCalledTimes(1);
    } finally {
      rename.mockRestore();
    }
    await checkTree("old", 0o751);
    await checkLocalFiles();
  });

  test("a failed first publication cleans up and can be retried", async () => {
    serve("new");
    const rename = spyOn(fs, "rename").mockRejectedValueOnce(new Error("publish failed"));
    try {
      await expect(installSkill("sample", { commandsDir })).rejects.toThrow("publish failed");
    } finally {
      rename.mockRestore();
    }
    expect(await fs.readdir(commandsDir)).toEqual([]);
    expect((await installSkill("sample", { commandsDir })).installed).toBe(true);
    await checkTree("new");
  });

  test("local additions and edits made during staging survive a forced refresh", async () => {
    await seed();
    const added = join(folder, "new-note");
    const note = join(folder, "scripts/notes");
    await writeFile(note, "initial");
    serve("new");
    const setMode = fs.chmod;
    const chmod = spyOn(fs, "chmod").mockImplementationOnce(async (file, mode) => {
      await writeFile(added, "user edit");
      await writeFile(note, "new user edit");
      return setMode(file, mode);
    });
    try {
      expect((await installSkill("sample", { commandsDir, force: true })).installed).toBe(true);
    } finally {
      chmod.mockRestore();
    }
    expect([await readFile(note, "utf8"), await readFile(added, "utf8").catch(() => "missing")])
      .toEqual(["new user edit", "user edit"]);
    await checkTree("new");
  });

  test("cleanup trouble after publication cannot turn success into a failed refresh", async () => {
    await seed();
    serve("new");
    const cleanup = spyOn(fs, "rm").mockRejectedValueOnce(new Error("cleanup denied"));
    const warn = spyOn(console, "warn").mockImplementation(() => {});
    try {
      const result = await installSkill("sample", { commandsDir, force: true });
      expect(result.installed).toBe(true);
      expect(warn).toHaveBeenCalledWith(expect.stringContaining("cleanup denied"));
    } finally {
      cleanup.mockRestore();
      warn.mockRestore();
    }
    expect(await listInstalledSkills(commandsDir)).toEqual(["sample"]);
    expect(await readFile(manifest, "utf8")).toBe("new guide");
    expect(await readFile(script, "utf8")).toBe("new script");
    await checkLocalFiles();
  });

  test("an install removes only our own scratch folders older than a day", async () => {
    const outside = join(root, "outside");
    const kept = [".golems-install-fresh1", ".golems-install-my-dir", ".golems-install-backup",
      ".golems-install-saved1", ".golems-install-linked"];
    await fs.mkdir(join(outside, "next"), { recursive: true });
    await fs.mkdir(join(commandsDir, ".golems-install-stale1/next"), { recursive: true });
    await fs.mkdir(join(commandsDir, ".golems-install-empty1"));
    await fs.mkdir(join(commandsDir, ".golems-install-fresh1/next"), { recursive: true });
    await fs.mkdir(join(commandsDir, ".golems-install-my-dir/next"), { recursive: true });
    await fs.mkdir(join(commandsDir, ".golems-install-backup/notes"), { recursive: true });
    await fs.mkdir(join(commandsDir, ".golems-install-saved1/old"), { recursive: true });
    const past = new Date(Date.now() - 25 * 60 * 60 * 1000);
    await fs.utimes(outside, past, past);
    await fs.symlink(outside, join(commandsDir, ".golems-install-linked"));
    for (const name of [...kept.slice(1, 4), ".golems-install-stale1", ".golems-install-empty1"]) {
      await fs.utimes(join(commandsDir, name), past, past);
    }
    serve("new");
    expect((await installSkill("sample", { commandsDir })).installed).toBe(true);
    expect((await fs.readdir(commandsDir)).sort()).toEqual([...kept, "sample"].sort());
    expect(await fs.readdir(outside)).toEqual(["next"]);
  });

  test("a read-only skill folder is reported by its error code and keeps the old copy", async () => {
    await seed();
    serve("new");
    await fs.chmod(folder, 0o555);
    try {
      await expect(installSkill("sample", { commandsDir, force: true })).rejects.toThrow("EACCES");
    } finally {
      await fs.chmod(folder, 0o755);
    }
    await checkTree("old", 0o751);
    await checkLocalFiles();
  });

  describe("without directory exchange", () => {
    const platform = process.platform;
    beforeEach(() => {
      Object.defineProperty(process, "platform", { value: "freebsd" });
    });
    afterEach(() => {
      Object.defineProperty(process, "platform", { value: platform });
    });

    test("a refresh lists only a complete skill at every step", async () => {
      await seed();
      serve("new");
      const seen: string[] = [];
      const look = async () => {
        const names = await listInstalledSkills(commandsDir);
        const texts = names.length ? [await readFile(manifest, "utf8"), await readFile(script, "utf8")] : [];
        seen.push([...names, ...texts].join(", "));
      };
      const move = fs.rename;
      const rename = spyOn(fs, "rename").mockImplementation(async (from, to) => {
        await look();
        await move(from, to);
        await look();
      });
      try {
        await installSkill("sample", { commandsDir, force: true });
      } finally {
        rename.mockRestore();
      }
      expect(seen).toEqual(["sample, old guide, old script", "", "", "sample, new guide, new script"]);
      await checkTree("new");
      await checkLocalFiles();
    });

    test("a refused second move puts the old version back", async () => {
      await seed();
      serve("new");
      const move = fs.rename;
      const rename = spyOn(fs, "rename").mockImplementation(async (from, to) => {
        if (String(from).endsWith("/next")) throw new Error("ENOSPC: disk full");
        return move(from, to);
      });
      try {
        await expect(installSkill("sample", { commandsDir, force: true })).rejects.toThrow("ENOSPC");
      } finally {
        rename.mockRestore();
      }
      expect(await listInstalledSkills(commandsDir)).toEqual(["sample"]);
      await checkTree("old", 0o751);
      await checkLocalFiles();
    });

    test("an old version that cannot go back is kept and named", async () => {
      await seed();
      serve("new");
      const move = fs.rename;
      const rename = spyOn(fs, "rename").mockImplementation(async (from, to) => {
        if (to === join(await fs.realpath(commandsDir), "sample")) throw new Error("ENOSPC: disk full");
        return move(from, to);
      });
      let message = "";
      try {
        await installSkill("sample", { commandsDir, force: true }).catch(error => { message = error.message; });
      } finally {
        rename.mockRestore();
      }
      const [hidden] = await fs.readdir(commandsDir);
      const old = join(commandsDir, String(hidden), "old");
      expect(message).toContain(join(String(hidden), "old"));
      expect(message).toContain("ENOSPC");
      expect(await readFile(join(old, "SKILL.md"), "utf8")).toBe("old guide");
      expect(await readFile(join(old, "notes"))).toEqual(Buffer.from([0, 255, 17]));
      expect(await listInstalledSkills(commandsDir)).toEqual([]);
      expect((await installSkill("sample", { commandsDir })).installed).toBe(true);
      expect(await readFile(manifest, "utf8")).toBe("new guide");
    });
  });
});
