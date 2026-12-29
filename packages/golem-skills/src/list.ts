import { lstat, readdir } from "node:fs/promises";
import { join } from "node:path";
import { listSkills } from "./github";
import { DEFAULT_COMMANDS_DIR, STAGING_PREFIX } from "./install";

export interface InstalledSkillEntry {
  name: string;
  source: "github" | "local";
}

function ignoreMissing(error: NodeJS.ErrnoException): undefined {
  if (error.code !== "ENOENT") throw error;
}

export async function listInstalledSkillEntries(
  commandsDir: string = DEFAULT_COMMANDS_DIR,
): Promise<InstalledSkillEntry[]> {
  const entries = await readdir(commandsDir).catch(ignoreMissing);
  const skills: InstalledSkillEntry[] = [];
  for (const entry of entries ?? []) {
    // Another process can remove one entry between readdir and lstat.
    const entryStat = await lstat(join(commandsDir, entry)).catch(ignoreMissing);
    if (!entryStat) continue;
    if (entryStat.isSymbolicLink()) {
      skills.push({ name: entry, source: "local" });
    } else if (entryStat.isDirectory() && !entry.startsWith(STAGING_PREFIX)) {
      skills.push({ name: entry, source: "github" });
    }
  }
  return skills;
}

export async function listInstalledSkills(
  commandsDir: string = DEFAULT_COMMANDS_DIR,
): Promise<string[]> {
  const entries = await listInstalledSkillEntries(commandsDir);
  return entries.map((entry) => entry.name);
}

export async function listRemoteSkills(): Promise<string[]> {
  return listSkills();
}
