// Test preload (node --import): make every macOS-only plist/signing command fail as if absent, the way
// it is on the Linux CI runner. The portable installer route (synthetic HOME -> named wrapper) must
// never reach one. Each refused call is appended to NO_NATIVE_LOG so a test can assert none happened.
import childProcess from 'node:child_process';
import { appendFileSync } from 'node:fs';
import { syncBuiltinESMExports } from 'node:module';
import path from 'node:path';

const native = new Set(['plutil', 'codesign', 'lsregister', 'scutil', 'xcrun', 'sips']);
const refused = command => typeof command === 'string' && path.isAbsolute(command) && native.has(path.basename(command));
function record(command) {
  if (process.env.NO_NATIVE_LOG) appendFileSync(process.env.NO_NATIVE_LOG, `${command}\n`);
  return Object.assign(Error(`spawnSync ${command} ENOENT`), { code: 'ENOENT', errno: -2, syscall: `spawnSync ${command}`, path: command });
}
for (const name of ['spawnSync', 'execFileSync', 'spawn', 'execFile']) {
  const original = childProcess[name];
  childProcess[name] = function (command, ...rest) {
    if (!refused(command)) return original.call(this, command, ...rest);
    const error = record(command);
    if (name === 'spawnSync') return { pid: 0, output: null, stdout: null, stderr: null, status: null, signal: null, error };
    throw error;
  };
}
syncBuiltinESMExports();
