// CLI preload. The builder uses absolute tool paths, so PATH shims would still sign for real.
import childProcess from 'node:child_process';
import { syncBuiltinESMExports } from 'node:module';
import { existsSync, mkdirSync, readFileSync, renameSync, writeFileSync } from 'node:fs';
import path from 'node:path';

const original = childProcess.spawnSync;
childProcess.spawnSync = function (program, args, options) {
  if (program === '/usr/bin/xcrun' && path.basename(args.at(-1)) === 'JobLauncher') {
    writeFileSync(args.at(-1), process.env.TEST_BUILD, { mode: 0o755 });
    return { status: 0 };
  }
  if (path.basename(program) !== 'codesign') return original(program, args, options);
  const bundle = args.at(-1);
  const signature = path.join(bundle, 'Contents/test-signature');
  const signer = path.join(bundle, 'Contents/test-signer');
  const launcher = readFileSync(path.join(bundle, 'Contents/MacOS/JobLauncher'), 'utf8');
  if (args.includes('--sign')) {
    writeFileSync(signature, launcher);
    if (process.env.TEST_FAIL === 'sign') return { status: 1, stderr: 'synthetic signing failure' };
    const identity = args[args.indexOf('--sign') + 1];
    const team = identity === 'other-team' ? 'SECOND1234' : 'FIRST12345';
    const authority = identity === 'other-authority' ? 'Apple Development' : 'Developer ID Application';
    writeFileSync(signer, identity === '-' ? 'Signature=adhoc\nTeamIdentifier=not set\n'
      : identity === 'unknown' ? 'TeamIdentifier=not set\n'
      : `Authority=${authority}: Example (${team})\nAuthority=Example CA\nTeamIdentifier=${team}\n`);
  } else if (args.includes('--display')) {
    return { status: 0, stderr: readFileSync(signer, 'utf8') };
  } else {
    if (args.join(' ') !== `--verify --strict ${bundle}`) throw Error('expected strict verification');
    if (readFileSync(signature, 'utf8') !== launcher) return { status: 1, stderr: 'bad signature' };
    if (launcher === process.env.TEST_BUILD && process.env.TEST_FAIL === 'verify') {
      return { status: 1, stderr: 'synthetic verification failure' };
    }
    if (launcher === process.env.TEST_BUILD && process.env.TEST_FAIL === 'collision') {
      // Change the destination between preflight and publication.
      const destination = path.join(process.env.HOME, 'apps', path.basename(bundle));
      if (existsSync(destination)) renameSync(destination, path.join(process.env.HOME, 'saved.app'));
      mkdirSync(destination);
    }
  }
  return { status: 0 };
};
syncBuiltinESMExports();
