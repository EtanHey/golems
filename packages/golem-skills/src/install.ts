import { cpSync, existsSync, lstatSync, readlinkSync } from "node:fs";
import { chmod, lstat, mkdir, mkdtemp, readdir, readFile, readlink, realpath, rename, rm, writeFile } from "node:fs/promises";
import { join, dirname, resolve } from "node:path";
import { homedir } from "node:os";
import { isDeepStrictEqual } from "node:util";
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

// Whether the displaced copy has a file or link that the installed tree lacks
// or holds differently. Downloaded files are replaced on purpose.
async function hasLateEdits(displaced: string, installed: string, downloaded: Set<string>, folder = ""): Promise<boolean> {
  const content = async (path: string) => (await lstat(path)).isFile() ? readFile(path) : readlink(path);
  for (const entry of await readdir(join(displaced, folder), { withFileTypes: true })) {
    const path = join(folder, entry.name);
    if (entry.isDirectory()) {
      if (await hasLateEdits(displaced, installed, downloaded, path)) return true;
    } else if (!downloaded.has(path)) {
      const saved = await content(join(displaced, path));
      if (!isDeepStrictEqual(saved, await content(join(installed, path)).catch(() => undefined))) return true;
    }
  }
  return false;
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
  const scratch = await mkdtemp(join(root, STAGING_PREFIX));
  const next = join(scratch, "next");
  const old = join(scratch, "old");
  let keep: boolean | undefined; // Set once the new tree is in place of an old one.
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
      const displaced = existsSync(old) ? old : next;
      const downloaded = new Set(files.map(file => join(file.path.slice(prefix.length))));
      let reason = "has edits made while the update ran";
      keep = await hasLateEdits(displaced, skillDir, downloaded).catch((error) => {
        reason = `could not be compared with the new one (${error.message})`;
        return true;
      });
      if (keep) console.warn(`The old copy of ${name} is kept at ${displaced} because it ${reason}.`);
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
    return { name, installed: true, skipped: false, source: "github", filesWritten: files.length };
  } finally {
    // An old version that could not go back is the user's only copy. Keep it.
    if (!(keep ?? existsSync(old))) await rm(scratch, { recursive: true, force: true }).catch((error) => {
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
