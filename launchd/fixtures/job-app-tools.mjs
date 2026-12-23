// Preloaded only in a builder subprocess whose working directory is its scratch home.
import assert from 'node:assert/strict';
import childProcess from 'node:child_process';
import fs from 'node:fs';
import { syncBuiltinESMExports } from 'node:module';
import path from 'node:path';

const fault = fs.readFileSync('fault', 'utf8');
const record = step => fs.appendFileSync('calls', step + '\n');
Object.defineProperty(process, 'platform', { value: 'darwin' });
childProcess.spawnSync = (tool, args) => {
  const target = args.at(-1);
  if (tool === '/usr/bin/xcrun') {
    assert.equal(args[0], 'clang');
    fs.writeFileSync(target, 'launcher', { mode: 0o755 });
  } else {
    assert.equal(tool, '/usr/bin/codesign');
    const verify = args[0] === '--verify';
    const step = verify ? 'verify' : 'sign';
    record(step);
    const seal = path.join(target, 'Contents', 'seal');
    if (verify) {
      assert.deepEqual(args, ['--verify', '--strict', target]);
      assert.equal(fs.readFileSync(seal, 'utf8'), 'signed');
      if (fault === 'empty-during-verify') {
        const destination = path.join('jobs', path.basename(target));
        fs.mkdirSync(destination);
        fs.writeFileSync('winner', String(fs.statSync(destination).ino));
      }
    } else {
      assert.ok(args.includes('--sign'));
      fs.writeFileSync(seal, 'signed');
    }
    if (fault === step) return { status: 1, stderr: 'injected ' + step };
  }
  return { status: 0, stdout: '' };
};

// Put a complete competing bundle in place *after* any final existence check.
const rename = fs.renameSync;
fs.renameSync = (source, destination) => {
  if (fault === 'publish') throw Error('injected publish');
  if (fault === 'race') {
    fs.cpSync(source, destination, { recursive: true, force: false, errorOnExist: true });
    fs.writeFileSync('winner', String(fs.statSync(destination).ino));
  }
  return rename(source, destination);
};
syncBuiltinESMExports();
