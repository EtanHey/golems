#!/usr/bin/env node
// Ratchet row boundary-custody-tracked-githooks: prints how many synthetic enrolled clones that
// track .githooks/pre-push end with a custody record other than {"original":".githooks"} OR did
// not run that tracked pre-push on a real push, after the real boundary installer took custody.
//
//   node scripts/ratchet/boundary-custody.mjs [--installer <path to boundary-clones.mjs>]
//
// Two clones under a scratch HOME's Gits folder, neither ever setting core.hooksPath, both with
// an origin naming the enrolled EtanHey/golems (one https, one ssh; nothing is fetched or pushed
// there):
//   fresh - tracks .githooks/pre-push before the installer first runs;
//   m1    - first installed while it tracked nothing, so its custody record reads
//           {"original":null} (the M1 shape, 17 Dec), then starts tracking .githooks/pre-push
//           and the installer runs again.
// Each clone then pushes to its own bare remote; the tracked hook writes a marker when it runs.
// The installer is the real CLI entry point (`--apply`), reached through HOME, never the live
// clones. Stdout carries only the number. Diagnostics go to stderr; any setup step that fails
// prints `ROW FAIL: <reason>` there and exits 1, so the row is MISSING.
import { spawnSync } from 'node:child_process';
import { existsSync, mkdirSync, mkdtempSync, readFileSync, realpathSync, rmSync, writeFileSync } from 'node:fs';
import { dirname, join, resolve } from 'node:path';
import { fileURLToPath } from 'node:url';

const repoRoot = resolve(dirname(fileURLToPath(import.meta.url)), '../..');
const args = process.argv.slice(2);
if (args.length && !(args.length === 2 && args[0] === '--installer')) {
  console.error('usage: boundary-custody.mjs [--installer <boundary-clones.mjs>]');
  process.exit(2);
}
const installer = resolve(args[1] ?? join(repoRoot, 'scripts/ci/boundary-clones.mjs'));
const fail = reason => { throw new Error(reason); };
const expected = JSON.stringify({ original: '.githooks' });

const scratchParent = join(repoRoot, 'docs.local/ratchet-boundary-custody');
mkdirSync(scratchParent, { recursive: true });
const scratch = realpathSync(mkdtempSync(join(scratchParent, 'run-')));
const home = join(scratch, 'home');
const gits = join(home, 'Gits');
mkdirSync(gits, { recursive: true });
const env = { ...process.env, HOME: home, GIT_CONFIG_NOSYSTEM: '1', GIT_TERMINAL_PROMPT: '0' };
delete env.GIT_DIR;
delete env.GIT_WORK_TREE;
delete env.GIT_INDEX_FILE;

function run(cmd, argv, cwd, what) {
  const r = spawnSync(cmd, argv, { cwd, env, encoding: 'utf8', timeout: 60_000, stdio: ['ignore', 'pipe', 'pipe'] });
  if (r.status !== 0) fail(`${what} exited ${r.status ?? r.signal}`);
  return r.stdout.trim();
}
const git = (repo, ...argv) => run('git', argv, repo, `git ${argv[0]}`);
function clone(name, origin) {
  const repo = join(gits, name);
  mkdirSync(repo);
  git(repo, 'init', '-q', '-b', 'main');
  git(repo, 'config', 'user.name', 'Ratchet Fixture');
  git(repo, 'config', 'user.email', 'ratchet@example.com');
  git(repo, 'remote', 'add', 'origin', origin);
  git(repo, 'commit', '--allow-empty', '-qm', 'seed');
  if (spawnSync('git', ['config', '--get', 'core.hooksPath'], { cwd: repo, env }).status !== 1) fail(`${name} has core.hooksPath set`);
  return repo;
}
function trackPrePush(repo) {
  mkdirSync(join(repo, '.githooks'));
  writeFileSync(join(repo, '.githooks/pre-push'), '#!/bin/sh\necho ran > .git/tracked-pre-push-ran\n', { mode: 0o755 });
  git(repo, 'add', '.githooks/pre-push');
  git(repo, 'commit', '-qm', 'track pre-push');
}
const install = what => console.error(run(process.execPath, [installer, '--apply'], home, `installer --apply (${what})`)
  .split('\n').map(line => line.replaceAll(scratch, '<scratch>')).join('\n'));
const recordFile = repo => join(repo, '.git/golems-boundary-hooks.json');
// The parsed record, re-serialized; anything unreadable or unparsable is its own value.
function custody(repo) {
  if (!existsSync(recordFile(repo))) return '<missing>';
  try { return JSON.stringify(JSON.parse(readFileSync(recordFile(repo), 'utf8'))); } catch { return '<unparsable>'; }
}

try {
  const m1 = clone('m1', 'git@github.com:EtanHey/golems.git');
  install('m1 tracks nothing yet');
  if (custody(m1) !== '{"original":null}') fail(`m1 precondition: custody record is ${custody(m1)}, not {"original":null}`);
  trackPrePush(m1);
  const fresh = clone('fresh', 'https://github.com/EtanHey/golems.git');
  trackPrePush(fresh);
  install('re-run');
  let wrong = 0;
  for (const [name, repo] of [['fresh', fresh], ['m1', m1]]) {
    const remote = join(scratch, `${name}-remote.git`);
    run('git', ['init', '--bare', '-q', remote], scratch, 'git init --bare');
    git(repo, 'push', '-q', remote, 'HEAD:refs/heads/main');
    const record = custody(repo);
    const ran = existsSync(join(repo, '.git/tracked-pre-push-ran'));
    if (record !== expected || !ran) wrong++;
    console.error(`clone=${name} custody=${record}${record === expected ? '' : ' (WRONG)'} tracked-pre-push=${ran ? 'ran' : 'DID NOT RUN'}`);
  }
  console.log(wrong);
} catch (e) {
  console.error(`ROW FAIL: ${e.message}`);
  process.exitCode = 1;
} finally {
  rmSync(scratch, { recursive: true, force: true });
}
