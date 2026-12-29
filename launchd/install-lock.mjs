// One empty marker directory. Its name identifies this acquisition, so a
// stale observation can never rename the next owner's marker.
import { randomBytes } from 'node:crypto';
import { mkdirSync, readdirSync, lstatSync, realpathSync, renameSync, rmdirSync } from 'node:fs';
import { basename, join } from 'node:path';
import { fileURLToPath } from 'node:url';

export function claimInstall(plist, pid = process.pid) {
  const lock = plist + '.install-lock';
  const marker = join(lock, `owner-${pid}-${Date.now()}-${randomBytes(4).toString('hex')}`);
  const held = `another install holds ${basename(plist, '.plist')}`;
  try { mkdirSync(lock, { mode: 0o700 }); }
  catch (error) {
    if (error.code !== 'EEXIST') throw error;
    if (!lstatSync(lock).isDirectory()) throw Error(`Inspect the unexpected non-directory lock at ${lock} before retrying.`);
    const [old, extra] = readdirSync(lock, { withFileTypes: true });
    const match = !extra && old?.isDirectory() && /^owner-([1-9]\d*)-(\d+)-[a-f0-9]+$/.exec(old.name);
    if (!match) throw Error(`${held} at ${lock}, retry later or use rmdir only if the lock is empty and no install or relocation is active.`);
    const owner = Number(match[1]);
    try { process.kill(owner, 0); }
    catch (probe) {
      if (probe.code === 'ESRCH') {
        try { renameSync(join(lock, old.name), marker); }
        catch (race) {
          if (race.code === 'ENOENT') throw Error(`The owner of ${lock} changed during takeover, retry when it finishes.`);
          throw race;
        }
        console.error(`PID ${owner} is gone, taking over ${lock}`);
        return marker;
      }
      if (probe.code !== 'EPERM') throw probe;
    }
    throw Error(`${held} (PID ${owner} since ${new Date(Number(match[2])).toISOString()}) at ${lock}, retry when it finishes.`);
  }
  try { mkdirSync(marker, { mode: 0o700 }); }
  catch (error) {
    rmdirSync(lock);
    throw Error(`Could not record the owner (${error.message}), check write access and retry.`);
  }
  return marker;
}

// The shell execs this helper inside command substitution. Its parent is the
// shell holding the lock, even in a batch subshell where Bash 3.2 shares $$.
if (process.argv[1]?.endsWith('/install-lock.mjs') && realpathSync(process.argv[1]) === fileURLToPath(import.meta.url)) {
  try { console.log(claimInstall(process.argv[2], process.ppid)); }
  catch (error) { console.error(`ERROR: ${error.message}`); process.exitCode = 1; }
}
