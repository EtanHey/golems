import {
  cp,
  mkdir,
  mkdtemp,
  rename,
  rm,
  writeFile,
  chmod,
  lstat,
  realpath,
  readlink,
} from "node:fs/promises";
import { join, dirname, resolve } from "node:path";
import { homedir } from "node:os";
import { getSkillFiles, downloadBytes, validateSkillName } from "./github";
import { replaceSkillDirectory } from "./publish";

export interface InstallOptions {
  commandsDir?: string;
  force?: boolean;
}

export interface InstallResult {
  name: string;
  installed: boolean;
  skipped: boolean;
  source: "github" | "local";
  filesWritten: number;
  error?: string;
}

// AIDEV-NOTE: ~/.claude/skills/ is the ONLY install target. Claude Code reads
// ~/.claude/skills/<name>/SKILL.md one level deep, but walks ~/.claude/commands/**/*.md
// recursively — a symlink there exposes every workflows/, references/ and evals/ file
// as a listed "skill", blowing the 40k-char skill-listing budget.
const DEFAULT_SKILLS_DIR = join(homedir(), ".claude", "skills");
// Re-export for backward compatibility — existing code imports DEFAULT_COMMANDS_DIR
export const DEFAULT_COMMANDS_DIR = DEFAULT_SKILLS_DIR;

// A staging directory never has a top-level SKILL.md and is not an installation.
export const STAGING_PREFIX = ".golems-install-";

async function installedEntry(skillDir: string) {
  try {
    const entry = await lstat(skillDir);
    if (!entry.isSymbolicLink() && !entry.isDirectory()) {
      throw new Error(`Cannot install at ${skillDir}. Move the existing file aside and retry.`);
    }
    const source = entry.isSymbolicLink() ? "local" : "github";
    return { source, dev: entry.dev, ino: entry.ino } as const;
  } catch (error) {
    if ((error as NodeJS.ErrnoException).code === "ENOENT") return undefined;
    throw error;
  }
}

function skipped(name: string, source: InstallResult["source"]): InstallResult {
  return { name, source, installed: false, skipped: true, filesWritten: 0 };
}

async function refuseLink(path: string): Promise<never> {
  const target = resolve(dirname(path), await readlink(path));
  throw new Error(`Refusing to replace a linked skill path: ${path} -> ${target}`);
}

// The root itself may be relocated. Never follow a link inside the copy when
// overlaying a download, even if its target is another installed skill.
async function destination(root: string, relativePath: string) {
  let path = root;
  for (const part of relativePath.split("/")) {
    if (!part || part === "." || part === ".." || part.includes("\\")) {
      throw new Error(`Invalid skill file path: ${relativePath}`);
    }
    path = join(path, part);
    const entry = await lstat(path).catch((error) => {
      if (error.code !== "ENOENT") throw error;
    });
    if (entry?.isSymbolicLink()) await refuseLink(path);
  }
  return path;
}

export async function installSkill(
  name: string,
  options: InstallOptions = {},
): Promise<InstallResult> {
  const skillsDir = options.commandsDir ?? DEFAULT_SKILLS_DIR;
  const force = options.force ?? false;
  validateSkillName(name);
  await mkdir(skillsDir, { recursive: true });
  const root = await realpath(skillsDir);
  const skillDir = join(root, name);
  const before = await installedEntry(skillDir);
  if (!force && before) return skipped(name, before.source);
  if (before?.source === "local") await refuseLink(skillDir);

  const files = await getSkillFiles(name);
  const prefix = `skills/golem-powers/${name}/`;
  if (!files.length) throw new Error(`No files to install for ${name}`);
  const downloads = [];
  for (const file of files) {
    if (!file.path.startsWith(prefix)) throw new Error(`Invalid skill file path: ${file.path}`);
    downloads.push({
      path: file.path.slice(prefix.length),
      bytes: await downloadBytes(file.download_url),
    });
  }

  const scratch = await mkdtemp(join(root, STAGING_PREFIX));
  const next = join(scratch, "next");
  try {
    if (before) {
      // Keep files the user added and preserve relative symlinks verbatim.
      await cp(skillDir, next, { recursive: true, verbatimSymlinks: true });
      if ((await lstat(next)).isSymbolicLink()) await refuseLink(next);
    }
    for (const file of downloads) {
      const path = await destination(next, file.path);
      await mkdir(dirname(path), { recursive: true });
      await writeFile(path, file.bytes);
      if (file.path.endsWith(".sh")) await chmod(path, 0o755);
    }

    // Another installer may have finished while this one was downloading.
    const current = await installedEntry(skillDir);
    if (!force && current) return skipped(name, current.source);
    if (current?.dev !== before?.dev || current?.ino !== before?.ino) {
      throw new Error(`Skill ${name} changed during installation. Please retry.`);
    }
    if (current) {
      await replaceSkillDirectory(next, skillDir);
    } else {
      try {
        await rename(next, skillDir);
      } catch (error) {
        // A nonempty directory published after the check wins the rename.
        const winner = await installedEntry(skillDir);
        if (!force && winner) return skipped(name, winner.source);
        throw error;
      }
    }
    return { name, installed: true, skipped: false, source: "github", filesWritten: files.length };
  } finally {
    await rm(scratch, { recursive: true, force: true });
  }
}

export async function installAllSkills(
  skillNames: string[],
  options: InstallOptions = {},
): Promise<InstallResult[]> {
  const results: InstallResult[] = [];
  for (const name of skillNames) {
    try {
      results.push(await installSkill(name, options));
    } catch (error) {
      const skillsDir = options.commandsDir ?? DEFAULT_SKILLS_DIR;
      const source =
        (await installedEntry(join(skillsDir, name)).catch(() => undefined))?.source ??
        "github";
      results.push({
        name,
        installed: false,
        skipped: false,
        source,
        filesWritten: 0,
        error: error instanceof Error ? error.message : String(error),
      });
    }
  }
  return results;
}
