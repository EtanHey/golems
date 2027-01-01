// Installer errors, Git commands and file backups.
import { spawnSync } from "node:child_process";
import { linkSync, lstatSync, mkdirSync, readlinkSync, renameSync, symlinkSync, unlinkSync } from "node:fs";

export function die(message, code = 1) {
  process.stderr.write(`install-hooks: ${message}\n`);
  process.exit(code);
}

export function gitProcess(cwd, args, options = {}) {
  const env = Object.fromEntries(Object.entries(process.env).filter(([key]) => !key.startsWith("GIT_")));
  return spawnSync("git", ["--no-optional-locks", "-C", cwd, "-c", "core.fsmonitor=false", "-c", "core.untrackedCache=false",
    "--no-replace-objects", ...args], { encoding: "utf8", ...options, env });
}
export function git(cwd, ...args) {
  const r = gitProcess(cwd, args);
  return r.status === 0 ? r.stdout.trim() : null;
}

export function mustGit(cwd, ...args) {
  const r = gitProcess(cwd, args);
  if (r.status !== 0) die(`git ${args.join(" ")} failed: ${r.stderr.trim()}`);
  return r.stdout.trim();
}

export function stamp() {
  return new Date().toISOString().replace(/[:.]/g, "").replace("T", "-").slice(0, 17);
}

export function createBackup(file, suffix, create) {
  const prefix = `${file}.bak-${stamp()}`;
  for (let n = 0; ; n++) {
    const name = prefix + (n ? `-${n}` : "") + suffix;
    try {
      create(name);
      return name;
    } catch (error) {
      if (error.code !== "EEXIST") throw error;
    }
  }
}

export function moveAside(file) {
  const kind = lstatSync(file);
  if (kind.isDirectory()) {
    // Reserve an empty directory exclusively before renaming over our own slot.
    const name = createBackup(file, "", at => mkdirSync(at, { mode: 0o700 }));
    renameSync(file, name);
    return name;
  }
  // macOS hard-links a symlink's target, so copy the symlink itself.
  const name = createBackup(file, "", at => kind.isSymbolicLink() ? symlinkSync(readlinkSync(file), at) : linkSync(file, at));
  unlinkSync(file);
  return name;
}
