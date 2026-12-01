// Test preload (node --import), macOS only: make a synthetic HOME look like the account's own home on the
// M4 (os.userInfo().homedir and scutil LocalHostName), so an installer takes the job-app route, and make
// every codesign call fail with "SYNTHETIC signing failure" before any real signing identity is used.
import childProcess from 'node:child_process';
import { syncBuiltinESMExports } from 'node:module';
import os from 'node:os';

const home = process.env.FAKE_ACCOUNT_HOME;
if (!home) throw Error('fake-signing-account: FAKE_ACCOUNT_HOME required');
const realUserInfo = os.userInfo;
os.userInfo = (...args) => ({ ...realUserInfo(...args), homedir: home });
const result = (status, stdout, stderr, encoding) => {
  const out = encoding ? stdout : Buffer.from(stdout), err = encoding ? stderr : Buffer.from(stderr);
  return { pid: 0, status, signal: null, stdout: out, stderr: err, output: [null, out, err] };
};
const original = childProcess.spawnSync;
childProcess.spawnSync = function (command, args, options) {
  if (command === '/usr/sbin/scutil') return result(0, 'MacBook-Pro\n', '', options?.encoding);
  if (command === '/usr/bin/codesign') return result(1, '', 'SYNTHETIC signing failure', options?.encoding);
  return original.call(this, command, args, options);
};
syncBuiltinESMExports();
