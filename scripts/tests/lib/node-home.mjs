import { execFileSync } from 'node:child_process';
import { realpathSync } from 'node:fs';
import { dirname, delimiter } from 'node:path';

// Under Bun, process.execPath would select Bun. Ask Node before changing HOME.
const { HOME, PATH } = process.env;
export const realNode = process.versions.bun ? execFileSync('node', ['-p', 'process.execPath'], {
  env: { HOME, PATH }, encoding: 'utf8',
}).trim() : process.execPath;

// Keep the original search order on hosts without a launcher.
const selected = execFileSync('sh', ['-c', 'command -v node'], { env: { PATH }, encoding: 'utf8' }).trim();
export const nodePath = realpathSync(selected) === realpathSync(realNode)
  ? PATH : dirname(realNode) + delimiter + PATH;
