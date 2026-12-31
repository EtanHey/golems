import { realpathSync } from 'node:fs';
import { fileURLToPath } from 'node:url';

// Installed skills are reached through links. Compare real files, or the script does nothing and exits 0.
export function startedDirectly(url) {
  if (!process.argv[1]) return false;
  try { return realpathSync(process.argv[1]) === realpathSync(fileURLToPath(url)); } catch { return false; }
}
