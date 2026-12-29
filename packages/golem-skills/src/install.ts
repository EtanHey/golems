import { cpSync, existsSync, lstatSync, readlinkSync } from "node:fs";
import { chmod, lstat, mkdir, mkdtemp, readdir, realpath, rename, rm, writeFile } from "node:fs/promises";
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
const STAGING_PREFIX = ".golems-install-";

export function isStagingDirectory(name: string) {
  return name.startsWith(STAGING_PREFIX) && /^[A-Za-z0-9]{6}$/.test(name.slice(STAGING_PREFIX.length));
}

// A killed install leaves its scratch folder behind. Remove it after a day,
// unless it holds more than "next": "old" can be the user's only copy.
async function removeStaleScratch(root: string) {
  for (const name of (await readdir(root)).filter(isStagingDirectory)) {
    const path = join(root, name);
    const entry = await lstat(path);
    if (!entry.isDirectory() || Date.now() - entry.mtimeMs < 24 * 60 * 60 * 1000) continue;
    if ((await readdir(path)).every(item => item === "next")) await rm(path, { recursive: true, force: true });
  }
}

function installedEntry(skillDir: string) {
  const entry = lstatSync(skillDir, { throwIfNoEntry: false });
  if (!entry) return;
  if (!entry.isSymbolicLink() && !entry.isDirectory()) {
    throw new Error(`Move the existing file at ${skillDir} aside and retry.`);
  }
  const source = entry.isSymbolicLink() ? "local" : "github";
  return { source, dev: entry.dev, ino: entry.ino } as const;
}

function skipped(name: string, source: InstallResult["source"]): InstallResult {
  return { name, source, installed: false, skipped: true, filesWritten: 0 };
}

function refuseLink(path: string): never {
  const target = resolve(dirname(path), readlinkSync(path));
  throw new Error(`Move the symlink at ${path} (points to ${target}) aside and retry.`);
}

// Only fill gaps in the finished download. Nothing writes through a copied
// link, and unrelated edits made while downloading survive the refresh.
function keepLocalFiles(current: string, next: string) {
  cpSync(current, next, {
    recursive: true,
    verbatimSymlinks: true,
    force: false,
    filter(from, to) {
      if (existsSync(to) && lstatSync(from).isSymbolicLink()) refuseLink(from);
      return true;
    },
  });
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
  const before = installedEntry(skillDir);
  if (!force && before) return skipped(name, before.source);
  if (before?.source === "local") refuseLink(skillDir);

  const files = await getSkillFiles(name);
  const prefix = `skills/golem-powers/${name}/`;
  if (!files.length) throw new Error(`No files found for ${name}. Check the skill name and retry.`);
  await removeStaleScratch(root).catch(() => {}); // A leftover never blocks an install.
  const scratch = await mkdtemp(join(root, STAGING_PREFIX));
  const next = join(scratch, "next");
  const old = join(scratch, "old");
  let published = false;
  try {
    for (const file of files) {
      const relative = file.path.slice(prefix.length);
      if (!file.path.startsWith(prefix) || relative.split("/").some(
        part => !part || part === "." || part === ".." || part.includes("\\"),
      )) {
        throw new Error(`Check the invalid file path ${file.path} before retrying.`);
      }
      const path = join(next, relative);
      await mkdir(dirname(path), { recursive: true });
      await writeFile(path, await downloadBytes(file.download_url), { flag: "wx" });
      if (file.path.endsWith(".sh")) await chmod(path, 0o755);
    }

    if (before) keepLocalFiles(skillDir, next);

    // A second installer can finish during either the download or the copy.
    const current = installedEntry(skillDir);
    if (!force && current) return skipped(name, current.source);
    if (current?.dev !== before?.dev || current?.ino !== before?.ino) {
      throw new Error(`Skill ${name} changed during installation, so retry the command.`);
    }
    if (current) {
      await replaceSkillDirectory(next, skillDir, old);
    } else {
      try {
        await rename(next, skillDir);
      } catch (error) {
        // A nonempty directory published after the check wins the rename.
        const winner = installedEntry(skillDir);
        if (!force && winner) return skipped(name, winner.source);
        throw error;
      }
    }
    published = true;
    return { name, installed: true, skipped: false, source: "github", filesWritten: files.length };
  } finally {
    // An old version that could not go back is the user's only copy. Keep it.
    if (published || !existsSync(old)) await rm(scratch, { recursive: true, force: true }).catch((error) => {
      console.warn(`Check leftover skill files at ${scratch} after cleanup failed (${error.message}).`);
    });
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
      const entry = await lstat(join(skillsDir, name)).catch(() => undefined);
      results.push({
        name,
        installed: false,
        skipped: false,
        source: entry?.isSymbolicLink() ? "local" : "github",
        filesWritten: 0,
        error: error instanceof Error ? error.message : String(error),
      });
    }
  }
  return results;
}
