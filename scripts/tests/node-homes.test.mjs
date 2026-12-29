import { test } from 'node:test';
import assert from 'node:assert/strict';
import { execFileSync, spawnSync } from 'node:child_process';
import { chmodSync, existsSync, mkdtempSync, writeFileSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { fileURLToPath } from 'node:url';

const root = fileURLToPath(new URL('../../', import.meta.url));

test('check catches direct and shebang launches in temporary homes', async () => {
  const { findings } = await import('../ci/check-node-homes.mjs');
  for (const [file, code] of [
    ['sample.py', "subprocess.run(" + "['node', script], env={'HOME': tmp})"],
    ['sample.ts', "Bun.spawn(" + "['npm', 'test'], { env: { HOME: dir } })"],
    ['sample.mjs', "spawnSync(" + "'npx', args, {env: {HOME: dir}})"],
    ['sample.bats', 'run env HOME="$dir" node script.js'],
    ['sample.sh', 'HOME="$dir" ./scripts/example'],
  ]) assert.deepEqual(findings(code, file, path => path === 'scripts/example'), [1], code);
});

test('check requires a reason for a launcher exception', async () => {
  const { findings } = await import('../ci/check-node-homes.mjs');
  const command = 'HOME="$dir" node -v # node-home: ';
  assert.deepEqual(findings(command, 'test.sh'), [1]);
  assert.deepEqual(findings(command + 'tests command lookup', 'test.sh'), []);
  assert.deepEqual(findings('HOME="$HOME" node -v', 'test.sh'), []);
  assert.deepEqual(findings('HOME="$dir" echo done\nnode -v', 'test.sh'), []);
});

function launcher() {
  const dir = mkdtempSync(join(tmpdir(), 'node-launcher-'));
  // Model a launcher that populates its cache on first use under each HOME.
  const stub = join(dir, 'node');
  writeFileSync(stub, `#!/bin/sh
if [ "$HOME" != "$(dirname "$0")" ]; then
  mkdir -p "$HOME/.local/share/vite-plus"
fi
exec '${process.execPath.replaceAll("'", "'\\''")}' "$@"
`);
  chmodSync(stub, 0o755);
  return { PATH: dir + ':' + process.env.PATH, HOME: dir, ORIGINAL: dir };
}

test('suite home stays free of launcher downloads', () => {
  const env = launcher();
  const manifest = join(env.HOME, 'lanes.json');
  const probe = join(env.HOME, 'probe');
  writeFileSync(probe, `#!/usr/bin/env node
if (process.env.HOME === process.env.ORIGINAL) process.exit(2);
if (require('node:fs').existsSync(process.env.HOME + '/.local/share/vite-plus')) process.exit(3);
console.log('clean fixture');
`, { mode: 0o755 });
  writeFileSync(manifest, JSON.stringify({ ownHome: true, timeoutSeconds: 30,
    units: [{ name: 'probe', seconds: 1, command: [probe] }] }));
  const result = spawnSync(process.execPath, ['scripts/ci/run-lanes.mjs', manifest],
    { cwd: root, env, encoding: 'utf8' });
  assert.equal(result.status, 0, result.stderr);
  assert.match(result.stdout, /clean fixture/);
});

test('fixture helpers resolve the runtime before changing home', () => {
  const bun = execFileSync('bun', ['-e', 'console.log(process.execPath)'], {
    env: { HOME: process.env.HOME, PATH: process.env.PATH }, encoding: 'utf8',
  }).trim();
  for (const [program, args] of [
    ['python3', ['-B', '-c', 'from node_home import real_node; print(real_node())']],
    ['bash', ['-c', 'source lib/node-home.bash && fixture_node']],
    [bun, ['-e', "import {realNode} from './lib/node-home.mjs'; console.log(realNode)"]],
  ]) {
    const env = launcher();
    const result = spawnSync(program, args, { cwd: join(root, 'scripts/tests'), env, encoding: 'utf8' });
    assert.equal(result.status, 0, result.stderr);
    const home = mkdtempSync(join(env.HOME, 'child-'));
    const run = spawnSync(result.stdout.trim(), ['-p', 'process.execPath'],
      { env: { ...env, HOME: home }, encoding: 'utf8' });
    assert.equal(run.status, 0, run.stderr);
    assert.equal(run.stdout.trim(), process.execPath);
    assert.equal(existsSync(join(home, '.local/share/vite-plus')), false);
  }
});
