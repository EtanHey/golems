// Test preload (node --import): every /bin/launchctl call goes to fake-launchctl-cli.mjs instead, so
// installer tests exercise their launchctl paths without touching launchd. The fake keeps its state and
// a call log in FAKE_LAUNCHCTL_DIR.
import childProcess from 'node:child_process';
import { syncBuiltinESMExports } from 'node:module';
import { fileURLToPath } from 'node:url';

const fake = fileURLToPath(new URL('./fake-launchctl-cli.mjs', import.meta.url));
for (const name of ['spawn', 'spawnSync', 'execFile', 'execFileSync']) {
  const original = childProcess[name];
  childProcess[name] = function (command, args, ...rest) {
    if (command === '/bin/launchctl') return original.call(this, process.execPath, [fake, ...(Array.isArray(args) ? args : [])], ...(Array.isArray(args) ? rest : [args, ...rest]));
    return original.call(this, command, args, ...rest);
  };
}
syncBuiltinESMExports();
