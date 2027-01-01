import { afterAll, beforeAll, expect, setDefaultTimeout, test } from 'bun:test';
import { execFileSync, spawnSync } from 'node:child_process';
import { createHash } from 'node:crypto';
import { chmodSync, copyFileSync, existsSync, lstatSync, mkdirSync, mkdtempSync, readFileSync, readlinkSync, readdirSync, realpathSync, renameSync, rmSync, symlinkSync, writeFileSync } from 'node:fs';
import { basename, dirname, join, resolve } from 'node:path';
import { tmpdir } from 'node:os';
import { pathToFileURL } from 'node:url';
import { buildRelease, shipped } from '../release/build-release.mjs';
import { realNode } from './lib/node-home.mjs';

const repo = resolve(import.meta.dir, '../..'), installer = join(repo, 'scripts/release/install.sh');
setDefaultTimeout(60_000);
const root = realpathSync(mkdtempSync(join(tmpdir(), 'golems-install-test-'))), source = join(root, 'source'), minimal = join(root, 'bin');
afterAll(() => rmSync(root, { recursive: true, force: true }));
let release, serial = 0;
// The system's own tool first: the first match on the caller's PATH can be a wrapper that hands the
// call on to the next one on PATH, which here would be this file's fake rm, so the two loop.
// Tools found in no system folder still come from PATH.
const systemTool = name => ['/usr/bin', '/bin', '/usr/sbin', '/sbin'].map(dir => join(dir, name)).find(path => existsSync(path))
  ?? execFileSync('/usr/bin/which', [name], { encoding: 'utf8' }).trim();
const git = (...args) => execFileSync('git', ['-C', source, ...args], { encoding: 'utf8' }).trim();
beforeAll(() => {
  mkdirSync(source); mkdirSync(minimal);
  // Snapshot the current payload into a scratch Git repo: P1 builds committed objects only.
  const paths = execFileSync('git', ['ls-files', '-z'], { cwd: repo, encoding: 'utf8' }).split('\0').filter(path => shipped(path) || path === 'package.json');
  for (const path of paths) {
    mkdirSync(dirname(join(source, path)), { recursive: true });
    copyFileSync(join(repo, path), join(source, path));
    chmodSync(join(source, path), lstatSync(join(repo, path)).mode & 0o777);
  }
  git('init', '-b', 'master'); git('config', 'user.name', 'Installer Fixture'); git('config', 'user.email', 'fixture@example.com');
  git('add', '.'); git('commit', '-m', 'current payload');
  release = buildRelease({ repo: source, out: join(root, 'assets') });
  for (const name of ['awk', 'basename', 'cat', 'chmod', 'cmp', 'cp', 'curl', 'cut', 'date', 'dirname', 'find', 'gzip', 'ln', 'mkdir', 'mktemp', 'mv', 'readlink', 'rm', 'rmdir', 'sed', 'sh', 'shasum', 'sort', 'tar', 'xargs']) {
    symlinkSync(systemTool(name), join(minimal, name));
  }
}, 60_000);
function home() { const dir = join(root, `home-${serial++}`); mkdirSync(dir); return dir; }
function install(dir, extra = [], tarball = release.tarball, sums = join(root, 'assets/SHA256SUMS')) {
  return spawnSync('/bin/sh', [installer, '--from-file', tarball, '--sums', sums, ...extra], { env: { ...process.env, HOME: dir, PATH: minimal }, encoding: 'utf8' });
}
const ok = result => { expect(result.stderr).toBe(''); expect(result.status).toBe(0); };
const catalog = () => JSON.parse(readFileSync(join(repo, 'skills/catalog.json'))).roots;
for (const previous of [false, true]) test(`link failure retains activation until a writable retry completes (previous release: ${previous})`, () => {
  const dir = home(), prefix = join(dir, '.golems');
  if (previous) ok(install(dir));
  const current = join(prefix, 'current'), receipt = join(prefix, 'release.json'), history = join(prefix, 'release-history');
  const before = previous ? [readlinkSync(current), readFileSync(receipt, 'utf8'), readFileSync(history, 'utf8')] : null;
  const next = previous ? upgrade() : release;
  const sync = join(prefix, 'skills/golem-powers/pr-loop'), skills = join(dir, '.claude/skills');
  mkdirSync(sync, { recursive: true }); writeFileSync(join(sync, 'SKILL.md'), 'sync skill');
  mkdirSync(skills, { recursive: true });
  if (previous) rmSync(join(skills, 'pr-loop'));
  symlinkSync(sync, join(skills, 'pr-loop'));
  chmodSync(skills, 0o555);
  let failed;
  try { failed = install(dir, [], next.tarball, join(dirname(next.tarball), 'SHA256SUMS')); }
  finally { chmodSync(skills, 0o755); }
  expect(failed.status).not.toBe(0);
  expect(failed.stderr).toContain('Permission denied');
  if (previous) {
    expect([readlinkSync(current), readFileSync(receipt, 'utf8'), readFileSync(history, 'utf8')]).toEqual(before);
  } else {
    expect(existsSync(current)).toBe(false);
    expect(existsSync(receipt)).toBe(false);
    expect(existsSync(history)).toBe(false);
    expect(existsSync(join(prefix, 'bin/golems-cli'))).toBe(false);
  }
  ok(install(dir, [], next.tarball, join(dirname(next.tarball), 'SHA256SUMS')));
  expect(readlinkSync(current)).toBe(`releases/${next.version}`);
  expect(readlinkSync(join(skills, 'pr-loop'))).toBe(join(prefix, 'current/skills/golem-powers/pr-loop'));
  expect(existsSync(join(skills, 'pr-loop/SKILL.md'))).toBe(true);
  expect(lstatSync(join(prefix, 'bin/golems-cli')).mode & 0o777).toBe(0o755);
  expect(readFileSync(history, 'utf8').split('\n')[0]).toBe(next.version);
  expect(JSON.parse(readFileSync(receipt)).version).toBe(next.version);
});
for (const target of ['.claude/skills/pr-loop', '.golems/current']) test(`GNU mv failure preserves its diagnostic (${target})`, () => {
  const dir = home(), bin = join(dir, 'gnu-bin'); mkdirSync(bin);
  for (const name of readdirSync(minimal).filter(name => name !== 'mv')) symlinkSync(join(minimal, name), join(bin, name));
  writeFileSync(join(bin, 'mv'), `#!/bin/sh
case "$1" in
  --version) printf 'mv (GNU coreutils) fixture\\n'; exit 0 ;;
  -fT)
    if [ "$3" = "$HOME/${target}" ]; then printf 'mv: fixture Permission denied\\n' >&2; exit 1; fi
    exec '${join(minimal, 'mv')}' '${process.platform === 'darwin' ? '-fh' : '-fT'}' "$2" "$3" ;;
  -fh) printf "mv: invalid option -- 'h'\\n" >&2; exit 1 ;;
  *) exec '${join(minimal, 'mv')}' "$@" ;;
esac
`, { mode: 0o755 });
  const result = spawnSync('/bin/sh', [installer, '--from-file', release.tarball, '--sums', join(root, 'assets/SHA256SUMS')], {
    env: { ...process.env, HOME: dir, PATH: bin }, encoding: 'utf8',
  });
  expect(result.status).not.toBe(0);
  expect(result.stderr).toContain('fixture Permission denied');
  expect(result.stderr).not.toContain('invalid option');
  expect(existsSync(join(dir, '.golems/current'))).toBe(false);
});
test('fresh install links exactly the per-client catalog, never support directories', () => {
  const dir = home(); ok(install(dir));
  for (const [client, names] of Object.entries(catalog())) {
    expect(readdirSync(join(dir, `.${client}/skills`)).sort()).toEqual([...names].sort());
    for (const name of names) expect(existsSync(join(dir, `.${client}/skills`, name, 'SKILL.md'))).toBe(true);
  }
  const manifest = JSON.parse(readFileSync(join(dir, '.golems/current/MANIFEST.json')));
  expect(manifest.files.some(file => file.path === 'skills/catalog.json')).toBe(true);
  expect(manifest.files.some(file => file.path === 'launchd/named-program.mjs')).toBe(true);
});
for (const customPrefix of [false, true]) test(`adopts golems-sync links and retires only owned links (custom prefix: ${customPrefix})`, () => {
  const dir = home(), prefix = join(dir, customPrefix ? 'custom-prefix' : '.golems');
  const sync = join(prefix, 'skills/golem-powers'), foreign = join(dir, 'foreign');
  mkdirSync(foreign); writeFileSync(join(foreign, 'sentinel'), 'foreign content');
  for (const name of ['pr-loop', 'retired']) {
    mkdirSync(join(sync, name), { recursive: true });
    writeFileSync(join(sync, name, 'SKILL.md'), 'sync content');
  }
  // A similar prefix and a sync-tree alias to foreign content are not owned.
  const other = `${sync}-other/retired`; mkdirSync(other, { recursive: true });
  symlinkSync(foreign, join(sync, 'foreign-alias'));
  for (const client of ['.claude', '.agents']) {
    const skills = join(dir, client, 'skills'); mkdirSync(skills, { recursive: true });
    symlinkSync(join(sync, 'pr-loop'), join(skills, 'pr-loop'));
    symlinkSync(join(sync, 'retired'), join(skills, 'retired'));
    symlinkSync(foreign, join(skills, 'coach'));
    symlinkSync(join(sync, 'foreign-alias'), join(skills, 'foreign'));
    symlinkSync(other, join(skills, 'other-prefix'));
    symlinkSync('cycle', join(skills, 'cycle'));
    mkdirSync(join(skills, 'orc')); writeFileSync(join(skills, 'orc/SKILL.md'), 'custom content');
  }
  const result = install(dir, ['--prefix', prefix]); ok(result);
  for (const client of ['.claude', '.agents']) {
    const skills = join(dir, client, 'skills');
    expect(readlinkSync(join(skills, 'pr-loop'))).toBe(join(prefix, 'current/skills/golem-powers/pr-loop'));
    expect(readdirSync(skills)).not.toContain('retired');
    expect(result.stdout).toContain(`Adopted golems-sync link ${join(skills, 'pr-loop')}`);
    expect(result.stdout).toContain(`Removed retired golems-sync link ${join(skills, 'retired')}`);
    expect(readlinkSync(join(skills, 'coach'))).toBe(foreign);
    expect(readlinkSync(join(skills, 'foreign'))).toBe(join(sync, 'foreign-alias'));
    expect(readlinkSync(join(skills, 'other-prefix'))).toBe(other);
    expect(readlinkSync(join(skills, 'cycle'))).toBe('cycle');
    expect(readFileSync(join(skills, 'orc/SKILL.md'), 'utf8')).toBe('custom content');
  }
  expect(readFileSync(join(sync, 'retired/SKILL.md'), 'utf8')).toBe('sync content');
  expect(readFileSync(join(sync, 'pr-loop/SKILL.md'), 'utf8')).toBe('sync content');
  expect(readFileSync(join(foreign, 'sentinel'), 'utf8')).toBe('foreign content');
});
test('mixed links preserve other repos, redirects and real directories with replacement enabled', () => {
  const dir = home(), checkout = join(dir, 'Gits/golems/skills/golem-powers');
  mkdirSync(join(checkout, 'pr-loop'), { recursive: true });
  const foreign = join(dir, 'Gits/brainlayer/skills/agada-bench'); mkdirSync(foreign, { recursive: true });
  const creator = join(dir, 'Gits/skill-creator/skills/skill-creator'); mkdirSync(creator, { recursive: true });
  const worktree = join(dir, 'Gits/golems/.worktrees/demo/skills/golem-powers/coach'); mkdirSync(worktree, { recursive: true });
  symlinkSync(foreign, join(checkout, 'agada-bench'));
  symlinkSync(foreign, join(checkout, 'foreign-alias'));
  for (const client of ['.claude', '.agents']) {
    const skills = join(dir, client, 'skills'); mkdirSync(skills, { recursive: true });
    symlinkSync('../../Gits/golems/skills/golem-powers/pr-loop', join(skills, 'pr-loop'));
    symlinkSync(join(checkout, 'agada-bench'), join(skills, 'agada-bench'));
    symlinkSync(creator, join(skills, 'skill-creator'));
    symlinkSync(worktree, join(skills, 'coach'));
    symlinkSync(join(checkout, 'foreign-alias/missing/skill'), join(skills, 'fleet-wrap'));
    mkdirSync(join(skills, 'orc')); writeFileSync(join(skills, 'orc/SKILL.md'), 'custom skill');
  }
  const result = install(dir, ['--replace-checkout-links']); ok(result);
  expect(result.stdout).toContain('Keeping existing link'); expect(result.stdout).toContain('Keeping existing path');
  for (const [client, names] of Object.entries(catalog())) {
    const skills = join(dir, `.${client}/skills`);
    expect(readdirSync(skills).sort()).toEqual([...names].sort());
    expect(readlinkSync(join(skills, 'pr-loop'))).toContain('/current/skills/');
    expect(readlinkSync(join(skills, 'coach'))).toContain('/current/skills/');
    expect(realpathSync(join(skills, 'agada-bench'))).toBe(foreign);
    expect(readlinkSync(join(skills, 'fleet-wrap'))).toBe(join(checkout, 'foreign-alias/missing/skill'));
    expect(readlinkSync(join(skills, 'skill-creator'))).toBe(creator);
    expect(readFileSync(join(skills, 'orc/SKILL.md'), 'utf8')).toBe('custom skill');
  }
});
test('real Codex skills root migrates catalog checkout and release links through agents only', () => {
  const dir = home(), skills = join(dir, '.codex/skills'), checkout = join(dir, 'Gits/golems/skills/golem-powers');
  mkdirSync(skills, { recursive: true });
  for (const name of catalog().agents.filter(name => name !== 'golem-install')) {
    symlinkSync(`${checkout}/${name}/`, join(skills, name));
  }
  const foreign = join(dir, 'Gits/brainlayer/skills/agada-bench'); mkdirSync(foreign, { recursive: true });
  rmSync(join(skills, 'agada-bench')); symlinkSync(foreign, join(skills, 'agada-bench'));
  mkdirSync(checkout, { recursive: true }); symlinkSync(foreign, join(checkout, 'redirect'));
  rmSync(join(skills, 'fleet-wrap')); symlinkSync(join(checkout, 'redirect/missing'), join(skills, 'fleet-wrap'));
  rmSync(join(skills, 'orc')); mkdirSync(join(skills, 'orc')); writeFileSync(join(skills, 'orc/SKILL.md'), 'custom skill');
  rmSync(join(skills, 'coach')); symlinkSync(join(dir, '.golems/releases/retired/skills/golem-powers/coach'), join(skills, 'coach'));
  rmSync(join(skills, 'cyber')); symlinkSync(join(dir, 'Gits/golems/.worktrees/old/skills/golem-powers/cyber/'), join(skills, 'cyber'));
  for (const name of ['.system', 'codex-primary-runtime']) {
    mkdirSync(join(skills, name)); writeFileSync(join(skills, name, 'sentinel'), name);
  }
  for (const name of ['.hidden', 'uncatalogued']) symlinkSync(`${checkout}/${name}/`, join(skills, name));
  symlinkSync(join(dir, '.golems/releases/retired/skills/golem-powers/retired'), join(skills, 'retired'));
  const kept = ['agada-bench', 'fleet-wrap', 'orc', '.system', 'codex-primary-runtime', '.hidden', 'uncatalogued', 'retired'];
  const before = kept.map(name => hookEntry(join(skills, name)));
  const result = install(dir, ['--replace-checkout-links']); ok(result);
  expect(lstatSync(skills).isDirectory()).toBe(true);
  for (const name of catalog().agents.filter(name => !kept.includes(name))) {
    expect(readlinkSync(join(skills, name))).toBe(join(dir, '.agents/skills', name));
    expect(realpathSync(join(skills, name))).toBe(join(dir, '.golems/releases', release.version, 'skills/golem-powers', name));
  }
  expect(kept.map(name => hookEntry(join(skills, name)))).toEqual(before);
  for (const name of kept) expect(result.stdout).toContain(join(skills, name));
  ok(install(dir, ['--replace-checkout-links']));
  expect(kept.map(name => hookEntry(join(skills, name)))).toEqual(before);
});
test('real Codex skills root keeps checkout links without opt-in and adds missing catalog entries', () => {
  const dir = home(), skills = join(dir, '.codex/skills'), checkout = join(dir, 'Gits/golems/skills/golem-powers/pr-loop/');
  mkdirSync(skills, { recursive: true }); symlinkSync(checkout, join(skills, 'pr-loop'));
  symlinkSync(join(dir, '.golems/releases/old/skills/golem-powers/coach'), join(skills, 'coach'));
  const result = install(dir); ok(result);
  expect(readlinkSync(join(skills, 'pr-loop'))).toBe(checkout);
  expect(result.stdout).toContain(`Keeping checkout link ${join(skills, 'pr-loop')}; use --replace-checkout-links`);
  expect(readlinkSync(join(skills, 'golem-install'))).toBe(join(dir, '.agents/skills/golem-install'));
  expect(readlinkSync(join(skills, 'coach'))).toBe(join(dir, '.agents/skills/coach'));
});
test('existing Codex skills root symlinks are preserved without modifying their targets', () => {
  for (const agents of [true, false]) {
    const dir = home(), target = join(dir, agents ? '.agents/skills' : 'other-skills');
    mkdirSync(target, { recursive: true }); writeFileSync(join(target, 'sentinel'), 'untouched');
    mkdirSync(join(dir, '.codex')); symlinkSync(target, join(dir, '.codex/skills'));
    const result = install(dir, ['--replace-checkout-links']); ok(result);
    expect(readlinkSync(join(dir, '.codex/skills'))).toBe(target);
    expect(readFileSync(join(target, 'sentinel'), 'utf8')).toBe('untouched');
    if (!agents) expect(readdirSync(target)).toEqual(['sentinel']);
  }
});
test('catalog errors fail before client or activation writes, including missing SKILL.md', () => {
  for (const change of [
    value => { value.roots.claude.push('../escape'); },
    value => { value.roots.agents.push('collab-guard'); },
    value => { value.roots.claude.push(value.roots.claude[0]); },
    value => { value.roots.agents = 'pr-loop'; },
  ]) {
    const dir = home(), [tarball, sums] = repack(payload => {
      const at = join(payload, 'skills/catalog.json'), value = JSON.parse(readFileSync(at)); change(value);
      writeFileSync(at, JSON.stringify(value));
      const manifestAt = join(payload, 'MANIFEST.json'), manifest = JSON.parse(readFileSync(manifestAt));
      manifest.files.find(file => file.path === 'skills/catalog.json').sha256 = createHash('sha256').update(readFileSync(at)).digest('hex');
      writeFileSync(manifestAt, JSON.stringify(manifest));
    });
    const result = install(dir, [], tarball, sums);
    expect(result.status).not.toBe(0); expect(result.stderr).toContain('catalog');
    expect(existsSync(join(dir, '.golems/current'))).toBe(false);
    expect(existsSync(join(dir, '.claude/skills'))).toBe(false);
  }
});
test('catalog upgrade removes only retired release links and refreshes pinned release links', () => {
  const dir = home(); ok(install(dir));
  const retired = 'pr-loop', at = join(source, 'skills/catalog.json'), original = readFileSync(at);
  const value = JSON.parse(original);
  for (const names of Object.values(value.roots)) names.splice(names.indexOf(retired), 1);
  const skills = join(dir, '.claude/skills');
  symlinkSync(join(dir, '.golems/releases', release.version, 'skills/golem-powers/_shared'), join(skills, '_shared'));
  symlinkSync('../../.golems/releases/missing/skills/golem-powers/retired', join(skills, 'retired'));
  symlinkSync(join(dir, 'Gits/other/skills/demo'), join(skills, 'foreign'));
  mkdirSync(join(skills, 'custom'));
  rmSync(join(skills, 'orc')); symlinkSync(join(dir, '.golems/releases', release.version, 'skills/golem-powers/orc'), join(skills, 'orc'));
  const next = upgrade(() => writeFileSync(at, JSON.stringify(value)));
  try {
    ok(install(dir, [], next.tarball, join(dirname(next.tarball), 'SHA256SUMS')));
    expect(existsSync(join(skills, retired))).toBe(false);
    expect(readdirSync(skills)).not.toContain(retired); expect(readdirSync(skills)).not.toContain('_shared');
    expect(readdirSync(skills)).not.toContain('retired');
    expect(readlinkSync(join(skills, 'foreign'))).toContain('/Gits/other/');
    expect(lstatSync(join(skills, 'custom')).isDirectory()).toBe(true);
    expect(readlinkSync(join(skills, 'orc'))).toContain('/current/skills/');
  } finally { writeFileSync(at, original); git('add', '.'); git('commit', '-m', 'restore catalog fixture'); }
});
for (const realCodex of [false, true]) test(`installed-skills fixture row passes for catalog checkout links versus release install (real Codex root: ${realCodex})`, () => {
  const left = home(), right = home();
  if (realCodex) {
    const skills = join(right, '.codex/skills'), checkout = join(right, 'Gits/golems/skills/golem-powers');
    mkdirSync(skills, { recursive: true });
    for (const name of catalog().agents) {
      mkdirSync(join(checkout, name), { recursive: true });
      writeFileSync(join(checkout, name, 'SKILL.md'), 'stale checkout content');
      symlinkSync(`${checkout}/${name}/`, join(skills, name));
    }
  }
  ok(install(right, realCodex ? ['--replace-checkout-links'] : []));
  for (const [client, names] of Object.entries(catalog())) {
    const skills = join(left, `.${client}/skills`); mkdirSync(skills, { recursive: true });
    for (const name of names) symlinkSync(join(source, 'skills/golem-powers', name), join(skills, name));
  }
  mkdirSync(join(left, '.codex'));
  if (realCodex) {
    mkdirSync(join(left, '.codex/skills'));
    for (const name of catalog().agents) symlinkSync(join(left, '.agents/skills', name), join(left, '.codex/skills', name));
  } else symlinkSync(join(left, '.agents/skills'), join(left, '.codex/skills'));
  for (const dir of [left, right]) writeFileSync(join(dir, '.claude/settings.json'), '{"enabledPlugins":{}}');
  const result = spawnSync('python3', ['-c', `
import hashlib, importlib.util, json, sys
from unittest.mock import patch
from pathlib import Path
spec=importlib.util.spec_from_file_location('parity', sys.argv[1]); parity=importlib.util.module_from_spec(spec); spec.loader.exec_module(parity)
pins=[{key: hashlib.sha256((label+key).encode()).hexdigest() for key in ('machine','hostname','home')} for label in ('checkout','release')]
with patch.object(parity, 'observed_identity', side_effect=pins):
    with patch.object(Path, 'home', return_value=Path(sys.argv[2])): left=parity.inventory()
    with patch.object(Path, 'home', return_value=Path(sys.argv[3])): right=parity.inventory()
required={'schema':2,'identities':pins,'roots':{root:{'readable':list(left['roots'][root]['entries']), 'allow_broken':[], 'allow_empty':[], 'target_aliases':{}} for root in parity.ROOTS}}
paths=[Path(sys.argv[3])/name for name in ('left.json','right.json','required.json')]
for at, document in zip(paths,(left,right,required)): at.write_text(json.dumps(document))
import subprocess
result=subprocess.run([sys.executable,sys.argv[1],'--left',str(paths[0]),'--right',str(paths[1]),'--requirements',str(paths[2])],capture_output=True,text=True)
print(result.stdout,end=''); print(result.stderr,end='',file=sys.stderr); sys.exit(result.returncode)
`, join(repo, 'scripts/ratchet/installed-skills.py'), left, right], { encoding: 'utf8' });
  ok(result); const row = JSON.parse(result.stdout);
  expect(row.measurement).toBe('fixture'); expect(row.error_count).toBe(0);
  expect(row.name_content_parity).toBe(true); expect(row.required_readable_valid).toBe(true);
});
test('real Codex retirement removes only exact agents links owned by the release', () => {
  const dir = home(), skills = join(dir, '.codex/skills'), agents = join(dir, '.agents/skills');
  mkdirSync(skills, { recursive: true }); ok(install(dir));
  const foreign = join(dir, 'Gits/other/skills/custom'); mkdirSync(foreign, { recursive: true });
  writeFileSync(join(foreign, 'SKILL.md'), 'foreign content');
  symlinkSync(foreign, join(agents, 'foreign'));
  mkdirSync(join(agents, 'custom')); writeFileSync(join(agents, 'custom/SKILL.md'), 'user custom');
  for (const name of ['foreign', 'custom']) symlinkSync(join(agents, name), join(skills, name));
  const pinned = join(dir, '.golems/releases', release.version, 'skills/golem-powers/pr-loop');
  symlinkSync(pinned, join(agents, '.hidden')); symlinkSync(join(agents, '.hidden'), join(skills, '.hidden'));
  symlinkSync(pinned, join(skills, 'direct-release'));
  symlinkSync(join(dir, 'Gits/golems/skills/golem-powers/old/'), join(skills, 'old-checkout'));
  symlinkSync('../../.agents/skills/pr-loop', join(skills, 'relative'));
  symlinkSync(`${agents}/pr-loop/`, join(skills, 'trailing'));
  rmSync(join(skills, 'orc')); mkdirSync(join(skills, 'orc')); writeFileSync(join(skills, 'orc/SKILL.md'), 'custom orc');
  mkdirSync(join(skills, '.system')); writeFileSync(join(skills, '.system/sentinel'), 'system');
  const kept = ['foreign', 'custom', '.hidden', 'direct-release', 'old-checkout', 'relative', 'trailing', 'orc', '.system'];
  const before = kept.map(name => hookEntry(join(skills, name)));
  const at = join(source, 'skills/catalog.json'), original = readFileSync(at), value = JSON.parse(original);
  for (const names of Object.values(value.roots)) for (const name of ['pr-loop', 'orc']) names.splice(names.indexOf(name), 1);
  const next = upgrade(() => writeFileSync(at, JSON.stringify(value)));
  try {
    const result = install(dir, [], next.tarball, join(dirname(next.tarball), 'SHA256SUMS')); ok(result);
    expect(readdirSync(skills)).not.toContain('pr-loop');
    expect(result.stdout).toContain(`Removed retired release link ${join(skills, 'pr-loop')}`);
    expect(kept.map(name => hookEntry(join(skills, name)))).toEqual(before);
    for (const name of kept) expect(result.stdout).toContain(`Keeping existing path ${join(skills, name)}`);
  } finally { writeFileSync(at, original); git('add', '.'); git('commit', '-m', 'restore retirement catalog fixture'); }
});
// Both links of the retired layer, in each client's root, for each place such a link can point to.
// The checkouts exist and prove themselves, but no longer have the two folders. Their names say nothing.
function provenCheckout(at) {
  for (const file of ['skills/catalog.json', 'scripts/release/install.sh', 'skills/golem-powers/pr-loop/SKILL.md']) {
    mkdirSync(dirname(join(at, file)), { recursive: true }); writeFileSync(join(at, file), '');
  }
  return join(at, 'skills/golem-powers');
}
function plantRetired(dir = home()) {
  const gone = [], main = provenCheckout(join(dir, 'Gits/golems')), worktree = provenCheckout(join(dir, 'worktrees/golems/t3-example'));
  // After an install the Codex root is a link to the agents root: nothing more to plant there.
  for (const client of existsSync(join(dir, '.codex/skills')) ? ['.claude', '.agents'] : ['.claude', '.agents', '.codex']) {
    const skills = join(dir, client, 'skills'); mkdirSync(skills, { recursive: true });
    symlinkSync(join(main, 'cmux'), join(skills, 'cmux'));
    symlinkSync(`${worktree}/cmux-agents/`, join(skills, 'cmux-agents'));
    gone.push(join(skills, 'cmux'), join(skills, 'cmux-agents'));
  }
  return { dir, gone };
}
const present = paths => paths.filter(path => { try { return lstatSync(path); } catch { return false; } });
for (const previous of [false, true]) test(`a retired layer's links into a checkout go, a person's own stay (previous release: ${previous})`, () => {
  const { dir, gone } = plantRetired();
  if (previous) {
    // An older release is current, so the links retire in the phase after activation.
    const old = join(dir, '.golems/releases/2026.01.01-aaaaaaa'); mkdirSync(old, { recursive: true });
    symlinkSync('releases/2026.01.01-aaaaaaa', join(dir, '.golems/current'));
  }
  const check = () => spawnSync('node', [join(repo, 'scripts/sync/retired-layers.mjs'), '--home', dir], { encoding: 'utf8' });
  expect(check().status).toBe(1);
  const result = install(dir); ok(result);
  expect(present(gone)).toEqual([]);
  expect(check().stdout).toBe('retired layers: nothing left\n');
  for (const path of gone) expect(result.stdout.split(`Removed retired layer link ${path}\n`)).toHaveLength(2);
});
const keptOnce = (result, paths) => {
  for (const path of paths) expect(result.stdout.split('\n').filter(line => line.startsWith('Keeping existing') && line.endsWith(path) || line.includes(`${path} -> `))).toHaveLength(1);
};
test("a retired layer's link stays when its checkout is gone, does not prove itself, or the target has another name", () => {
  const dir = home(), personal = join(dir, 'projects/golems/skills/golem-powers/cmux'); mkdirSync(personal, { recursive: true });
  const other = join(provenCheckout(join(dir, 'Gits/golems')), 'custom'), missing = join(dir, 'gone/golems/skills/golem-powers/cmux'), own = [];
  for (const [client, name, target] of [['.claude', 'cmux', personal], ['.claude', 'cmux-agents', other], ['.agents', 'cmux', missing],
    ['.agents', 'cmux-agents', other], ['.codex', 'cmux', personal], ['.codex', 'cmux-agents', other]]) {
    const path = join(dir, client, 'skills', name); mkdirSync(dirname(path), { recursive: true });
    symlinkSync(target, path); own.push(path);
  }
  const result = install(dir); ok(result);
  expect(present(own)).toEqual(own); keptOnce(result, own);
});
test("Codex and Gemini links that forward to the agents folder go with a retired layer's agents links, and stay with them", () => {
  for (const goes of [true, false]) {
    const dir = home(), agents = join(dir, '.agents/skills'), skills = join(dir, '.codex/skills');
    mkdirSync(agents, { recursive: true }); mkdirSync(skills, { recursive: true });
    if (goes) {
      symlinkSync(join(provenCheckout(join(dir, 'Gits/golems')), 'cmux'), join(agents, 'cmux'));
      symlinkSync(join(dir, '.golems/releases/old/skills/golem-powers/cmux-agents'), join(agents, 'cmux-agents'));
    } else {
      symlinkSync(join(dir, 'gone/golems/skills/golem-powers/cmux'), join(agents, 'cmux')); mkdirSync(join(agents, 'cmux-agents'));
    }
    symlinkSync(join(agents, 'cmux'), join(skills, 'cmux')); symlinkSync('../../.agents/skills/cmux-agents', join(skills, 'cmux-agents'));
    const gemini = join(dir, '.gemini/config/skills'); mkdirSync(gemini, { recursive: true });
    for (const name of ['cmux', 'cmux-agents']) symlinkSync(`../../../.agents/skills/${name}`, join(gemini, name));
    symlinkSync('../../../.agents/skills/own', join(gemini, 'own'));
    const paths = [agents, skills, gemini].flatMap(at => [join(at, 'cmux'), join(at, 'cmux-agents')]);
    ok(install(dir)); expect(present(paths)).toEqual(goes ? [] : paths);
    expect(present([join(gemini, 'own')])).toHaveLength(1);
  }
});
test("a Gemini link with a retired skill's name stays when it leads to a person's own folder, there or gone", () => {
  const dir = home(), gemini = join(dir, '.gemini/config/skills'), own = [join(gemini, 'cmux'), join(gemini, 'cmux-agents')];
  mkdirSync(gemini, { recursive: true }); mkdirSync(join(dir, 'projects/skills/cmux'), { recursive: true });
  symlinkSync('../../../projects/skills/cmux', own[0]); symlinkSync('../../../projects/skills/cmux-agents', own[1]);
  const result = install(dir); ok(result);
  expect(present(own)).toEqual(own); expect(result.stdout).not.toContain('Removed retired');
});
test('a retired list that is not whole or cannot be read stops the install before activation and is named', () => {
  const list = 'standards/retired-layers.json', whole = readFileSync(join(repo, list), 'utf8');
  const stopped = (dir, tarball, sums) => {
    const { gone } = plantRetired(dir), result = install(dir, [], tarball, sums);
    expect(result.status).toBe(1); expect(result.stderr.trim().split('\n')).toEqual([expect.stringContaining(list)]);
    expect(present(gone)).toEqual(gone);
  };
  // Cut off right after the first skills array; valid JSON without the layers; a layer without its skills;
  // a word that names the right type where the type itself belongs.
  for (const text of [whole.slice(0, whole.indexOf(']') + 1), '{"schema": 1}', '{"schema": 1, "layers": [{"name": "cmux"}]}',
    '{"layers": [{"skills": ["cmux"]}, {"skills": "array"}]}', '{"layers": [{"skills": ["cmux"]}, "object"]}', '{"layers": "array"}']) {
    const dir = home(), [tarball, sums] = repack(payload => {
      writeFileSync(join(payload, list), text);
      const at = join(payload, 'MANIFEST.json'), manifest = JSON.parse(readFileSync(at));
      manifest.files.find(file => file.path === list).sha256 = createHash('sha256').update(text).digest('hex');
      writeFileSync(at, JSON.stringify(manifest));
    });
    stopped(dir, tarball, sums); expect(existsSync(join(dir, '.golems/current'))).toBe(false);
  }
  const dir = home(); ok(install(dir));
  const at = join(dir, '.golems/releases', release.version, list), before = readFileSync(join(dir, '.golems/release.json'), 'utf8');
  chmodSync(at, 0o000);
  try { stopped(dir); } finally { chmodSync(at, 0o644); }
  expect(readFileSync(join(dir, '.golems/release.json'), 'utf8')).toBe(before);
});
test('an older release without the list installs again as the way back and removes no layer link', () => {
  const list = join(source, 'standards/retired-layers.json'), original = readFileSync(list);
  const at = join(source, 'scripts/release/install.sh'), script = readFileSync(at, 'utf8');
  try {
    // Without split phases the running installer applies its own rules, but not its own list.
    const older = upgrade(() => { rmSync(list); writeFileSync(at, script.replace(/^# GOLEMS_(LINK_PHASE_PROTOCOL|SPLIT_LINK_PHASES)=1\n/gm, '')); });
    const dir = home(); ok(install(dir)); const { gone } = plantRetired(dir);
    ok(install(dir, [], older.tarball, join(dirname(older.tarball), 'SHA256SUMS')));
    expect(readlinkSync(join(dir, '.golems/current'))).toBe(`releases/${older.version}`);
    expect(present(gone)).toEqual(gone);
  } finally { writeFileSync(list, original); writeFileSync(at, script); git('add', '.'); git('commit', '-m', 'restore list fixture'); }
});
test("a retired layer's links into a release go, and only links into golems go", () => {
  const plant = () => {
    const dir = home(), mine = join(dir, 'my-skills/cmux'), gone = [], own = [];
    mkdirSync(mine, { recursive: true }); writeFileSync(join(mine, 'SKILL.md'), 'my own');
    for (const client of ['.claude', '.agents', '.codex']) {
      const skills = join(dir, client, 'skills'); mkdirSync(skills, { recursive: true });
      own.push(join(skills, 'cmux'));
      if (client === '.codex') mkdirSync(join(skills, 'cmux')); else symlinkSync(mine, join(skills, 'cmux'));
      symlinkSync(join(dir, '.golems/releases/old/skills/golem-powers/cmux-agents'), join(skills, 'cmux-agents'));
      gone.push(join(skills, 'cmux-agents'));
    }
    return { dir, mine, gone, own };
  };
  const { dir, mine, gone, own } = plant(), result = install(dir); ok(result);
  expect(present(gone)).toEqual([]); expect(present(own)).toEqual(own);
  expect(readFileSync(join(mine, 'SKILL.md'), 'utf8')).toBe('my own');
  for (const path of own) expect(result.stdout.split('\n').filter(line => line.startsWith('Keeping existing') && line.includes(` ${path}`))).toHaveLength(1);
  // Broken copy: an installer that goes by the name alone also takes the person's own link.
  const at = join(source, 'scripts/release/install.sh'), original = readFileSync(at, 'utf8');
  const broken = original.replace(/^ {2}\[ "\$checkout" != "\$2" \] && .*$/m, '  return 0');
  expect(broken).not.toBe(original);
  try {
    const bad = upgrade(() => writeFileSync(at, broken)), again = plant();
    ok(install(again.dir, [], bad.tarball, join(dirname(bad.tarball), 'SHA256SUMS')));
    expect(present(again.own)).not.toEqual(again.own);
  } finally { writeFileSync(at, original); git('add', '.'); git('commit', '-m', 'restore installer fixture'); }
});
test('real Codex links report creation and a checkout swap to custom agents content', () => {
  const dir = home(), skills = join(dir, '.codex/skills'), target = join(dir, '.agents/skills/pr-loop');
  mkdirSync(skills, { recursive: true }); mkdirSync(target, { recursive: true });
  writeFileSync(join(target, 'SKILL.md'), 'user custom');
  symlinkSync(join(dir, 'Gits/golems/skills/golem-powers/pr-loop/'), join(skills, 'pr-loop'));
  const result = install(dir, ['--replace-checkout-links']); ok(result);
  expect(readFileSync(join(skills, 'pr-loop/SKILL.md'), 'utf8')).toBe('user custom');
  for (const name of ['pr-loop', 'golem-install']) {
    const line = `Linked ${join(skills, name)} -> ${join(dir, '.agents/skills', name)}`;
    expect(result.stdout.split('\n').filter(output => output === line)).toHaveLength(1);
  }
  const repeat = install(dir, ['--replace-checkout-links']); ok(repeat);
  expect(repeat.stdout).not.toContain('Linked ');
});
test('fresh install without git, node or bun links both clients and writes release.json', () => {
  const dir = home(), result = install(dir); ok(result);
  expect(result.stdout).toContain('PATH');
  expect(result.stdout).toContain(release.commit);
  expect(result.stdout).toContain(createHash('sha256').update(readFileSync(release.tarball)).digest('hex'));
  const prefix = join(dir, '.golems');
  expect(readlinkSync(join(prefix, 'current'))).toBe(`releases/${release.version}`);
  expect(readlinkSync(join(dir, '.codex/skills'))).toBe(join(dir, '.agents/skills'));
  for (const client of ['.claude', '.agents']) expect(readlinkSync(join(dir, client, 'skills/pr-loop'))).toBe(join(prefix, 'current/skills/golem-powers/pr-loop'));
  expect(JSON.parse(readFileSync(join(prefix, 'release.json')))).toMatchObject({ version: release.version, commit: release.commit, channel: 'nightly', manifest_sha256: createHash('sha256').update(readFileSync(join(root, 'assets/MANIFEST.json'))).digest('hex'), tarball_sha256: createHash('sha256').update(readFileSync(release.tarball)).digest('hex') });
  expect(existsSync(join(prefix, 'installed.json'))).toBe(false);
  expect(existsSync(join(prefix, 'current/scripts/release/install.sh'))).toBe(true);
  expect(JSON.parse(readFileSync(join(prefix, 'current/release-gate.json'))).repositories['EtanHey/golems'].artifact.kind).toBe('github-release');
  expect(spawnSync(join(prefix, 'bin/pr-watch'), ['--help'], { encoding: 'utf8' }).status).toBe(0);
  expect(spawnSync(join(prefix, 'bin/golems-cli'), ['--help'], { encoding: 'utf8', env: { ...process.env, HOME: dir } }).status).toBe(0);
});
test('second install is a no-op, including through the installed update wrapper', () => {
  const dir = home(); ok(install(dir));
  const metadata = readFileSync(join(dir, '.golems/release.json'));
  const result = install(dir); ok(result); expect(result.stdout).toContain('already current'); expect(result.stdout).toContain(release.commit); expect(result.stdout).toContain(createHash('sha256').update(readFileSync(release.tarball)).digest('hex'));
  expect(readFileSync(join(dir, '.golems/release.json'))).toEqual(metadata);
  const update = spawnSync(join(dir, '.golems/bin/golems-cli'), ['update', '--from-file', release.tarball, '--sums', join(root, 'assets/SHA256SUMS')], { env: { ...process.env, HOME: dir, PATH: minimal }, encoding: 'utf8' });
  ok(update); expect(update.stdout).toContain('already current');
});
test('already-current release reconciles sync links without replacing checkout links or metadata', () => {
  const dir = home(); ok(install(dir));
  const prefix = join(dir, '.golems'), metadata = readFileSync(join(prefix, 'release.json'));
  // Use a real Codex root to exercise its per-entry reconciliation too.
  rmSync(join(dir, '.codex/skills'));
  mkdirSync(join(dir, '.codex/skills'));
  const sync = join(prefix, 'skills/golem-powers');
  for (const client of ['.claude', '.agents', '.codex']) {
    const skills = join(dir, client, 'skills');
    if (existsSync(join(skills, 'pr-loop'))) rmSync(join(skills, 'pr-loop'));
    symlinkSync(join(sync, 'pr-loop'), join(skills, 'pr-loop'));
    if (existsSync(join(skills, 'coach'))) rmSync(join(skills, 'coach'));
    symlinkSync(join(dir, 'Gits/golems/skills/golem-powers/coach'), join(skills, 'coach'));
  }
  for (const client of ['.claude', '.agents']) symlinkSync(join(sync, 'retired'), join(dir, client, 'skills/retired'));
  symlinkSync(join(dir, '.agents/skills/retired'), join(dir, '.codex/skills/retired'));
  // An existing receipt must not cause an already-current run to require Node or reinstall hooks.
  mkdirSync(join(dir, '.claude/hooks')); writeFileSync(join(dir, '.claude/hooks/golems-hooks-release.json'), '{}');
  const bin = join(dir, 'no-download-or-extract'); mkdirSync(bin);
  for (const name of readdirSync(minimal).filter(name => !['curl', 'tar'].includes(name))) symlinkSync(join(minimal, name), join(bin, name));
  for (const name of ['curl', 'tar']) { writeFileSync(join(bin, name), '#!/bin/sh\nexit 98\n'); chmodSync(join(bin, name), 0o755); }
  const result = spawnSync('/bin/sh', [installer, '--from-file', release.tarball, '--sums', join(root, 'assets/SHA256SUMS')], {
    env: { ...process.env, HOME: dir, PATH: bin }, encoding: 'utf8',
  });
  ok(result); expect(result.stdout).toContain('already current');
  const pinned = spawnSync('/bin/sh', [installer, '--channel', `v${release.version}`], {
    env: { ...process.env, HOME: dir, PATH: bin }, encoding: 'utf8',
  });
  ok(pinned); expect(pinned.stdout).toContain('already current');
  for (const client of ['.claude', '.agents', '.codex']) {
    expect(readlinkSync(join(dir, client, 'skills/pr-loop'))).toBe(client === '.codex'
      ? join(dir, '.agents/skills/pr-loop') : join(prefix, 'current/skills/golem-powers/pr-loop'));
    expect(readlinkSync(join(dir, client, 'skills/coach'))).toBe(join(dir, 'Gits/golems/skills/golem-powers/coach'));
    expect(readdirSync(join(dir, client, 'skills'))).not.toContain('retired');
  }
  expect(readFileSync(join(prefix, 'release.json'))).toEqual(metadata);
  // Checkout migration also stays link-only when the release is already current.
  ok(install(dir, ['--replace-checkout-links']));
  expect(readlinkSync(join(dir, '.claude/skills/coach'))).toBe(join(prefix, 'current/skills/golem-powers/coach'));
  expect(readFileSync(join(prefix, 'release.json'))).toEqual(metadata);
});
test('upgrade uses new payload link rules instead of the running installer rules', () => {
  const dir = home(), legacy = join(dir, 'legacy-install.sh');
  const original = readFileSync(installer, 'utf8');
  const adoption = '\"$prefix/skills/golem-powers/\"*) adopted_sync=true ;;';
  // The launching generation has the handoff protocol but predates sync adoption.
  const legacyRules = original.replace(adoption, '');
  expect(legacyRules).not.toBe(original);
  writeFileSync(legacy, legacyRules);
  const sourceInstaller = join(source, 'scripts/release/install.sh');
  const old = upgrade(() => writeFileSync(sourceInstaller, legacyRules));
  const run = payload => spawnSync('/bin/sh', [legacy, '--from-file', payload.tarball, '--sums', join(dirname(payload.tarball), 'SHA256SUMS')], {
    env: { ...process.env, HOME: dir, PATH: minimal }, encoding: 'utf8',
  });
  try {
    ok(run(old));
    const link = join(dir, '.claude/skills/pr-loop'); rmSync(link);
    symlinkSync(join(dir, '.golems/skills/golem-powers/pr-loop'), link);
    const next = upgrade(() => writeFileSync(sourceInstaller, original));
    ok(run(next));
    expect(readlinkSync(join(dir, '.golems/current'))).toBe(`releases/${next.version}`);
    expect(readlinkSync(link)).toBe(join(dir, '.golems/current/skills/golem-powers/pr-loop'));
  } finally { writeFileSync(sourceInstaller, original); git('add', '.'); git('commit', '--allow-empty', '-m', 'restore fixture installer'); }
});
for (const [pinned, localeChange] of [[false, false], [true, false], [true, true]]) test(`prune replay recovers an actual unlink interrupted before history replacement (client pin: ${pinned}, locale change: ${localeChange})`, () => {
  const dir = home(), prefix = join(dir, '.golems'), bin = join(dir, 'bin');
  const old = ['aaaaaaa', 'bbbbbbb', 'ccccccc', 'ddddddd'].map(sha => `2026.01.01-${sha}`);
  mkdirSync(bin); mkdirSync(join(prefix, 'releases'), { recursive: true });
  for (const version of old) mkdirSync(join(prefix, 'releases', version));
  const history = `${old.join('\n')}\n`, target = join(prefix, 'releases', old[2]);
  writeFileSync(join(prefix, 'release-history'), history);
  if (pinned) {
    mkdirSync(join(prefix, 'release-pins'));
    const reason = localeChange ? 'Stable\u0085 scripts_dir' : 'Stable scripts_dir';
    writeFileSync(join(prefix, 'release-pins', 'audio-dashboard.pin'), `${old[3]}\taudio-dashboard\t${reason}\n`);
    writeFileSync(join(prefix, 'releases', old[3], 'client-file'), 'keep this release');
  }
  for (const name of readdirSync(minimal).filter(name => name !== 'rm')) symlinkSync(join(minimal, name), join(bin, name));
  writeFileSync(join(bin, 'rm'), `#!/bin/sh
"${join(minimal, 'rm')}" "$@" || exit
for arg do
  if [ "$arg" = '${target}' ]; then
    cp '${prefix}/release-history' '${dir}/history-at-unlink'
    [ ! -f '${prefix}/release-prune-plan' ] || cp '${prefix}/release-prune-plan' '${dir}/plan-at-unlink'
    exit 77
  fi
done
`); chmodSync(join(bin, 'rm'), 0o755);
  const result = spawnSync('/bin/bash', [installer, '--from-file', release.tarball, '--sums', join(root, 'assets/SHA256SUMS')], {
    env: { ...process.env, HOME: dir, PATH: bin, ...(localeChange && { LC_ALL: 'C' }) }, encoding: 'utf8',
  });
  expect(result.status).toBe(77);
  expect(existsSync(target)).toBe(false);
  expect(readFileSync(join(dir, 'history-at-unlink'), 'utf8')).toBe(history);
  expect(existsSync(join(dir, 'plan-at-unlink'))).toBe(true);
  expect(readFileSync(join(dir, 'plan-at-unlink'), 'utf8')).toContain(`prune\t${old[2]}\n`);
  if (localeChange) {
    // Same-version retry must replay a plan written in another locale.
    ok(spawnSync('/bin/sh', [installer, '--from-file', release.tarball, '--sums', join(root, 'assets/SHA256SUMS')], {
      env: { ...process.env, HOME: dir, PATH: minimal, LC_ALL: process.platform === 'darwin' ? 'en_US.UTF-8' : 'C.UTF-8' }, encoding: 'utf8',
    }));
  } else {
    ok(install(dir)); // Same-version retry must finish only the committed cleanup.
  }
  if (pinned) expect(readFileSync(join(dir, 'plan-at-unlink'), 'utf8')).toContain(`keep\t${old[3]}\taudio-dashboard: Stable scripts_dir\n`);
  expect(readFileSync(join(prefix, 'release-history'), 'utf8')).toBe(`${release.version}\n${old.slice(0, 2).join('\n')}\n${pinned ? `${old[3]}\n` : ''}`);
  expect(existsSync(join(prefix, 'releases', old[3]))).toBe(pinned);
  if (pinned) expect(readFileSync(join(prefix, 'releases', old[3], 'client-file'), 'utf8')).toBe('keep this release');
  expect(existsSync(join(prefix, 'release-prune-plan'))).toBe(false);
  expect(existsSync(join(prefix, 'current/scripts/release/install.sh'))).toBe(true);
});
// Small real releases keep the install sequences independent of the size of the full catalog.
const generations = [];
function generation(index) {
  const repo = join(root, 'small-repo'), env = { HOME: root, PATH: process.env.PATH };
  const git = (...args) => execFileSync('git', ['-C', repo, '-c', 'user.name=Fixture', '-c', 'user.email=f@example.com', ...args], { env });
  if (!generations.length) {
    mkdirSync(join(repo, 'scripts/release'), { recursive: true });
    copyFileSync(installer, join(repo, 'scripts/release/install.sh'));
    mkdirSync(join(repo, 'skills/golem-powers/demo'), { recursive: true });
    writeFileSync(join(repo, 'skills/catalog.json'), JSON.stringify({ schema: 1, roots: { claude: ['demo'], agents: ['demo'] } }));
    git('init', '-q');
  }
  while (generations.length <= index) {
    writeFileSync(join(repo, 'skills/golem-powers/demo/SKILL.md'), String(generations.length));
    git('add', '.');
    git('commit', '-qm', 'fixture release');
    generations.push(buildRelease({ repo, out: join(root, `small-${generations.length}`) }));
  }
  return generations[index];
}

function installGeneration(dir, next, script = installer, env = { HOME: dir, PATH: minimal }) {
  return spawnSync('/bin/sh', [script, '--from-file', next.tarball, '--sums', join(dirname(next.tarball), 'SHA256SUMS')],
    { env, encoding: 'utf8' });
}

for (const interrupted of ['release.json', 'release-prune-plan']) {
  test(`hook-free retry finishes interrupted ${interrupted} publication`, () => {
    const dir = home(), prefix = join(dir, '.golems'), first = generation(0), next = generation(1);
    ok(installGeneration(dir, first));
    const env = failingTool(dir, 'mv', `if [ "$3" = "$HOME/.golems/${interrupted}" ]; then exit 73; fi`);
    expect(installGeneration(dir, next, installer, env).status).toBe(73);
    expect(readlinkSync(join(prefix, 'current'))).toBe('releases/' + next.version);
    ok(installGeneration(dir, next));
    const receipt = readFileSync(join(prefix, 'release.json'), 'utf8');
    expect(JSON.parse(receipt).version).toBe(next.version);
    expect(readFileSync(join(prefix, 'release-history'), 'utf8')).toBe(next.version + '\n' + first.version + '\n');
    const retry = installGeneration(dir, next);
    ok(retry);
    expect(retry.stdout).toContain('already current');
    expect(readFileSync(join(prefix, 'release.json'), 'utf8')).toBe(receipt);
  });
}

for (const fault of ['CLI path', 'activation']) {
  test(`failed upgrade keeps retired links until activation passes (${fault})`, () => {
    const dir = home(), prefix = join(dir, '.golems'), first = generation(0), next = generation(1);
    ok(installGeneration(dir, first));
    const link = join(dir, '.agents/skills/old'), cli = join(prefix, 'bin/pr-watch');
    symlinkSync(join(prefix, 'current/skills/golem-powers/demo'), link);
    const env = failingTool(dir, 'mv', 'if [ "$3" = "$HOME/.golems/current" ]; then exit 73; fi');
    if (fault === 'CLI path') { rmSync(cli); mkdirSync(cli); }
    const failed = installGeneration(dir, next, installer, env);
    if (fault === 'CLI path') expect(failed.stderr).toContain('invalid CLI path');
    else expect(failed.status).toBe(73);
    expect(readlinkSync(join(prefix, 'current'))).toBe('releases/' + first.version);
    expect(readFileSync(join(link, 'SKILL.md'), 'utf8')).toBe('0');
    if (fault === 'CLI path') renameSync(cli, join(dir, 'obstruction'));
    ok(installGeneration(dir, next));
    expect(readdirSync(dirname(link))).not.toContain('old');
  });
}

function pinHistory(pending, receipt = true) {
  const dir = home(), prefix = join(dir, '.golems'), releases = join(prefix, 'releases');
  const history = join(prefix, 'release-history'), plan = join(prefix, 'release-prune-plan');
  const pin = join(prefix, 'release-pins/client.pin');
  const initial = [0, 1, 2, 3].map(generation);
  for (const item of initial) {
    const target = join(releases, item.version);
    mkdirSync(target, { recursive: true });
    execFileSync('tar', ['-xzf', item.tarball, '-C', target], { env: { HOME: dir, PATH: minimal } });
  }
  symlinkSync(`releases/${initial[0].version}`, join(prefix, 'current'));
  // Only a matching receipt proves that the first release is fully installed.
  const digest = file => createHash('sha256').update(readFileSync(file)).digest('hex');
  if (receipt) writeFileSync(join(prefix, 'release.json'), JSON.stringify({ version: initial[0].version, tarball_sha256: digest(initial[0].tarball),
    manifest_sha256: digest(join(releases, initial[0].version, 'MANIFEST.json')) }));
  writeFileSync(history, initial.map(item => item.version + '\n').join(''));
  if (pending) writeFileSync(plan, initial.map((item, i) => `${i < 3 ? 'keep' : 'prune'}\t${item.version}\n`).join(''));
  mkdirSync(dirname(pin));
  writeFileSync(pin, 'incomplete');
  return { dir, prefix, releases, history, plan, pin, initial };
}

for (const pending of [false, true]) test(`rollback followed by reactivation cancels stale pruning (pending: ${pending})`, () => {
  const { dir, releases, history, pin, initial } = pinHistory(pending);
  const [first, , , rollback] = initial, next = generation(4);
  for (const item of [next, rollback, next]) expect(installGeneration(dir, item).status).toBe(0);
  rmSync(pin);
  ok(installGeneration(dir, next));
  for (const item of [rollback, next, first]) expect(existsSync(join(releases, item.version))).toBe(true);
  expect(readFileSync(history, 'utf8').split('\n').slice(0, 3)).toEqual([next.version, rollback.version, first.version]);
});

// Exercise every nonempty sequence up to length three. Use an older
// installer's own path on the final run so it needs independent protection.
function pinSequences(prefix = []) {
  if (prefix.length === 3) return;
  for (const action of ['new', 'old', 'same']) {
    const actions = [...prefix, action];
    test(`pin recovery preserves recent and running releases after ${actions.join(' ')}`, () => {
      const { dir, releases, history, plan, pin, initial } = pinHistory(false);
      let recent = initial;
      for (const [i, step] of actions.entries()) {
        const item = step === 'new' ? generation(4 + i) : step === 'old' ? recent.at(-1) : recent[0];
        const result = installGeneration(dir, item);
        expect(result.status, result.stderr).toBe(0);
        recent = [item, ...recent.filter(entry => entry !== item)];
        expect(existsSync(plan)).toBe(false);
        expect(readFileSync(history, 'utf8').trim().split('\n')).toEqual(recent.map(entry => entry.version));
        expect(readdirSync(releases).sort()).toEqual(recent.map(entry => entry.version).sort());
      }
      rmSync(pin);
      const next = generation(7), running = recent.at(-1);
      ok(installGeneration(dir, next, join(releases, running.version, 'scripts/release/install.sh')));
      const kept = [next, recent[0], recent[1], running].map(entry => entry.version);
      expect(readFileSync(history, 'utf8').trim().split('\n')).toEqual(kept);
      expect(readdirSync(releases).sort()).toEqual(kept.sort());
    });
    pinSequences(actions);
  }
}
pinSequences();

test('interrupted plan cancellation saves all surviving releases before removing the plan', () => {
  const { dir, releases, history, plan, pin, initial } = pinHistory(true);
  // The journal alone knows the most recent and the oldest release. Another
  // planned release was already removed before the original interruption.
  const [current, previous, older, last] = initial, missing = '2026.01.01-aaaaaaa';
  writeFileSync(history, `${previous.version}\n${older.version}\n${missing}\n`);
  writeFileSync(plan, readFileSync(plan, 'utf8') + `prune\t${missing}\n`);
  const env = failingTool(dir, 'rm', 'if [ "$1" = "$HOME/.golems/release-prune-plan" ]; then exit 77; fi');
  expect(installGeneration(dir, current, installer, env).status).toBe(77);
  expect(existsSync(plan)).toBe(true);
  const kept = [current, previous, older, last].map(item => item.version);
  expect(readFileSync(history, 'utf8').trim().split('\n')).toEqual(kept);
  rmSync(pin);
  ok(installGeneration(dir, current));
  expect(existsSync(plan)).toBe(false);
  expect(readFileSync(history, 'utf8').trim().split('\n')).toEqual(kept);
  expect(readdirSync(releases).sort()).toEqual(kept.sort());
});

for (const pinned of [true, false]) test(`a release without a receipt finishes activation after pins are repaired (pinned: ${pinned})`, () => {
  const { dir, prefix, releases, history, plan, pin, initial } = pinHistory(true, false);
  const versions = initial.map(item => item.version);
  const env = failingTool(dir, 'rm', 'if [ "$1" = "$HOME/.golems/release-prune-plan" ]; then exit 77; fi');
  expect(installGeneration(dir, initial[0], installer, env).status).toBe(77);
  expect(existsSync(join(prefix, 'release.json'))).toBe(false);
  expect(readdirSync(releases).sort()).toEqual([...versions].sort());
  if (pinned) writeFileSync(pin, `${versions[3]}\tclient\tStill used\n`);
  else rmSync(pin);
  ok(installGeneration(dir, initial[0]));
  const kept = versions.slice(0, pinned ? 4 : 3);
  expect(JSON.parse(readFileSync(join(prefix, 'release.json'), 'utf8')).version).toBe(versions[0]);
  expect(existsSync(plan)).toBe(false);
  expect(readFileSync(history, 'utf8').trim().split('\n')).toEqual(kept);
  expect(readdirSync(releases).sort()).toEqual([...kept].sort());
});

const brokenPins = [
  ['unreadable folder', 'release-pins directory is unreadable'],
  ['linked folder', 'release-pins must be a directory'],
  ['file as folder', 'release-pins must be a directory'],
  ['unreadable pin', 'invalid release pin client.pin'],
  ['linked pin', 'invalid release pin client.pin'],
  ['malformed pin', 'invalid release pin client.pin'],
];
for (const phase of ['new plan', 'retry']) for (const [fault, warning] of brokenPins) {
  test(`incomplete pins defer cleanup on ${phase} with ${fault}`, () => {
    const dir = home(), prefix = join(dir, '.golems'), releases = join(prefix, 'releases');
    const pins = join(prefix, 'release-pins'), pin = join(pins, 'client.pin');
    const plan = join(prefix, 'release-prune-plan'), history = join(prefix, 'release-history');
    const old = ['aaaaaaa', 'bbbbbbb', 'ccccccc', 'ddddddd'].map(sha => `2026.01.01-${sha}`);
    const valid = `${old[3]}\tclient\tRequired\n`;
    for (const version of old) mkdirSync(join(releases, version), { recursive: true });
    writeFileSync(history, old.join('\n') + '\n');
    const pending = old.map((v, i) => `${i < 2 ? 'keep' : 'prune'}\t${v}\n`).join('');
    if (phase === 'retry') writeFileSync(plan, pending);
    if (fault === 'linked folder') {
      const other = join(dir, 'pins');
      mkdirSync(other);
      symlinkSync(other, pins);
    } else if (fault === 'file as folder') writeFileSync(pins, valid);
    else mkdirSync(pins);
    if (fault === 'linked pin') {
      writeFileSync(join(dir, 'original'), valid);
      symlinkSync(join(dir, 'original'), pin);
    } else if (fault !== 'file as folder') writeFileSync(pin, fault === 'malformed pin' ? old[3] : valid);
    const run = () => spawnSync('/bin/sh', [installer, '--from-file', release.tarball, '--sums', join(root, 'assets/SHA256SUMS')],
      { env: { HOME: dir, PATH: minimal }, encoding: 'utf8' });
    if (fault === 'unreadable folder') chmodSync(pins, 0);
    if (fault === 'unreadable pin') chmodSync(pin, 0);
    let result;
    try { result = run(); }
    finally {
      if (fault === 'unreadable folder') chmodSync(pins, 0o700);
      if (fault === 'unreadable pin') chmodSync(pin, 0o600);
    }
    expect(result.status).toBe(0);
    expect(result.stderr).toContain(`warning: ${warning}`);
    expect(readlinkSync(join(prefix, 'current'))).toBe(`releases/${release.version}`);
    expect(readdirSync(releases).sort()).toEqual([release.version, ...old].sort());
    expect(result.stderr.split('old releases kept because release pins could not be read')).toHaveLength(2);
    expect(existsSync(plan)).toBe(false);
    expect(readFileSync(history, 'utf8')).toBe([release.version, ...old].join('\n') + '\n');
    if (fault === 'linked folder' || fault === 'file as folder') {
      rmSync(pins);
      mkdirSync(pins);
    }
    if (fault === 'linked pin') rmSync(pin);
    writeFileSync(pin, valid);
    ok(run());
    expect(readdirSync(releases).sort()).toEqual([release.version, ...old].sort());
    const next = generation(4);
    ok(installGeneration(dir, next));
    const retained = [next.version, release.version, old[0], old[3]];
    expect(readFileSync(history, 'utf8')).toBe(retained.join('\n') + '\n');
    expect(readdirSync(releases).sort()).toEqual(retained.sort());
    expect(existsSync(plan)).toBe(false);
  });
}
test('a stale client pin warns without changing normal retention', () => {
  const dir = home(), prefix = join(dir, '.golems');
  const old = ['aaaaaaa', 'bbbbbbb', 'ccccccc'].map(sha => `2026.01.01-${sha}`);
  for (const version of old) mkdirSync(join(prefix, 'releases', version), { recursive: true });
  writeFileSync(join(prefix, 'release-history'), `${old.join('\n')}\n`);
  mkdirSync(join(prefix, 'release-pins'));
  const pin = '2026.01.01-ddddddd\taudio-dashboard\tStable scripts_dir\n';
  const pinPath = join(prefix, 'release-pins', 'audio-dashboard.pin');
  writeFileSync(pinPath, pin);
  const result = install(dir);
  expect(result.status).toBe(0);
  expect(result.stderr).toContain('warning: release pin audio-dashboard.pin names uninstalled release 2026.01.01-ddddddd');
  expect(readFileSync(pinPath, 'utf8')).toBe(pin);
  expect(readFileSync(join(prefix, 'release-history'), 'utf8')).toBe(`${release.version}\n${old.slice(0, 2).join('\n')}\n`);
  expect(readdirSync(join(prefix, 'releases')).sort()).toEqual([release.version, ...old.slice(0, 2)].sort());
});
test('prune replay honors a client pin registered after the plan was written', () => {
  const dir = home(), prefix = join(dir, '.golems'), old = '2026.01.01-aaaaaaa';
  ok(install(dir));
  mkdirSync(join(prefix, 'releases', old));
  writeFileSync(join(prefix, 'release-prune-plan'), `keep\t${release.version}\nprune\t${old}\n`);
  mkdirSync(join(prefix, 'release-pins'));
  writeFileSync(join(prefix, 'release-pins', 'client.pin'), `${old}\tclient\tLate pin\n`);
  ok(install(dir));
  expect(existsSync(join(prefix, 'releases', old))).toBe(true);
  expect(readFileSync(join(prefix, 'release-history'), 'utf8')).toBe(`${release.version}\n${old}\n`);
});
function failingTool(dir, name, body) {
  const bin = join(dir, 'bin');
  mkdirSync(bin);
  writeFileSync(join(bin, name), `#!/bin/sh
${body}
exec "${join(minimal, name)}" "$@"
`, { mode: 0o755 });
  return { HOME: dir, PATH: `${bin}:${minimal}` };
}

test('a failed pin lookup leaves every planned release and the journal intact', () => {
  const dir = home(), prefix = join(dir, '.golems');
  const first = '2026.01.01-aaaaaaa', pinned = '2026.01.01-bbbbbbb';
  for (const version of [first, pinned]) mkdirSync(join(prefix, 'releases', version), { recursive: true });
  const plan = join(prefix, 'release-prune-plan'), rows = `prune\t${first}\nprune\t${pinned}\n`;
  writeFileSync(plan, rows);
  writeFileSync(join(prefix, 'release-history'), `${first}\n${pinned}\n`);
  mkdirSync(join(prefix, 'release-pins'));
  writeFileSync(join(prefix, 'release-pins/client.pin'), `${pinned}\tclient\tLate pin\n`);
  const env = failingTool(dir, 'awk', `case "$*" in *"version=${pinned}"*"/release-pins") exit 74 ;; esac`);
  const result = spawnSync('/bin/sh', [installer, '--from-file', release.tarball, '--sums', join(root, 'assets/SHA256SUMS')],
    { env, encoding: 'utf8' });
  expect(readdirSync(join(prefix, 'releases')).sort()).toEqual([first, pinned]);
  expect(readFileSync(plan, 'utf8')).toBe(rows);
  expect(readFileSync(join(prefix, 'release-history'), 'utf8')).toBe(`${first}\n${pinned}\n`);
  expect(result.status).toBe(1);
  expect(result.stderr).toContain(`cannot check release pins for ${pinned}`);
});

test('a failed pin lookup while planning reports the release and publishes no plan', () => {
  const dir = home(), prefix = join(dir, '.golems');
  const env = failingTool(dir, 'awk', 'case "$*" in *"/release-pins") exit 74 ;; esac');
  const result = spawnSync('/bin/sh', [installer, '--from-file', release.tarball, '--sums', join(root, 'assets/SHA256SUMS')],
    { env, encoding: 'utf8' });
  expect(result.status).toBe(1);
  expect(result.stderr).toContain(`cannot check release pins for ${release.version}`);
  expect(existsSync(join(prefix, 'release-prune-plan'))).toBe(false);
});

for (const tool of ['find', 'readlink']) test(`a failed ${tool} check prevents pruning`, () => {
  const dir = home(), prefix = join(dir, '.golems'), old = '2026.01.01-aaaaaaa';
  const target = join(prefix, 'releases', old), plan = join(prefix, 'release-prune-plan');
  mkdirSync(target, { recursive: true });
  symlinkSync('releases/previous', join(prefix, 'current'));
  writeFileSync(plan, `prune\t${old}\n`);
  const env = failingTool(dir, tool, 'exit 74');
  const result = spawnSync('/bin/sh', [installer, '--from-file', release.tarball, '--sums', join(root, 'assets/SHA256SUMS')],
    { env, encoding: 'utf8' });
  expect(existsSync(target)).toBe(true);
  expect(existsSync(plan)).toBe(true);
  expect(result.status).toBe(1);
  expect(result.stderr).toContain(tool === 'find' ? 'cannot check release for symlinks' : 'cannot read current release link');
});

for (const client of ['.agents', '.codex']) test(`a failed catalog lookup keeps the ${client} skill link`, () => {
  const dir = home(), prefix = join(dir, '.golems'), work = join(dir, 'work');
  mkdirSync(work);
  writeFileSync(join(work, 'catalog'), 'agents\tactive\n');
  const link = join(dir, client, 'skills/active');
  const target = client === '.agents' ? join(prefix, 'releases/previous/active') : join(dir, '.agents/skills/active');
  mkdirSync(dirname(link), { recursive: true });
  symlinkSync(target, link);
  const env = failingTool(dir, 'awk', `case "$*" in *"name=active"*"/client-catalog") exit 74 ;; esac`);
  const result = spawnSync('/bin/sh', [installer, prefix, work, 'false'],
    { env: { ...env, GOLEMS_INSTALL_PHASE: 'reconcile-skills' }, encoding: 'utf8' });
  expect(readlinkSync(link)).toBe(target);
  expect(result.status).toBe(1);
  expect(result.stderr).toContain('cannot check skill catalog');
});

test('a failed link lookup keeps a retired skill even with partial output', () => {
  const dir = home(), prefix = join(dir, '.golems'), work = join(dir, 'work');
  mkdirSync(work);
  writeFileSync(join(work, 'catalog'), '');
  const link = join(dir, '.codex/skills/old'), target = join(dir, '.agents/skills/old');
  mkdirSync(dirname(link), { recursive: true });
  symlinkSync(target, link);
  const env = failingTool(dir, 'readlink', `echo "${target}"; exit 74`);
  const result = spawnSync('/bin/sh', [installer, prefix, work, 'false'],
    { env: { ...env, GOLEMS_INSTALL_PHASE: 'reconcile-skills' }, encoding: 'utf8' });
  ok(result);
  expect(readlinkSync(link)).toBe(target);
});

test('pruning retains the installed generation and the generation running this installer', () => {
  const dir = home(), prefix = join(dir, '.golems');
  const old = ['aaaaaaa', 'bbbbbbb', 'ccccccc', 'ddddddd', 'eeeeeee'].map(sha => `2026.01.01-${sha}`);
  for (const version of old) mkdirSync(join(prefix, 'releases', version), { recursive: true });
  const running = join(prefix, 'releases', old[3], 'scripts/release/install.sh');
  mkdirSync(dirname(running), { recursive: true }); copyFileSync(installer, running);
  symlinkSync(`releases/${old[4]}`, join(prefix, 'current'));
  writeFileSync(join(prefix, 'release-history'), `${old.join('\n')}\n`);
  ok(spawnSync('/bin/bash', [running, '--from-file', release.tarball, '--sums', join(root, 'assets/SHA256SUMS')], {
    env: { ...process.env, HOME: dir, PATH: minimal }, encoding: 'utf8',
  }));
  expect(existsSync(join(prefix, 'releases', old[2]))).toBe(false);
  for (const version of [release.version, old[3], old[4]]) {
    expect(existsSync(join(prefix, 'releases', version))).toBe(true);
    expect(readFileSync(join(prefix, 'release-history'), 'utf8')).toContain(`${version}\n`);
  }
});
test('prune replay rechecks protected generations and validates every row before deleting', () => {
  const dir = home(), prefix = join(dir, '.golems'), old = '2026.01.01-aaaaaaa'; ok(install(dir));
  const running = join(prefix, 'releases', old, 'scripts/release/install.sh');
  mkdirSync(dirname(running), { recursive: true }); copyFileSync(installer, running);
  const plan = join(prefix, 'release-prune-plan'), metadata = readFileSync(join(prefix, 'release.json'));
  writeFileSync(plan, `prune\t${old}\nprune\t../invalid\n`);
  const invalid = install(dir);
  expect(invalid.status).not.toBe(0); expect(invalid.stderr).toContain('invalid release prune plan');
  expect(existsSync(running)).toBe(true);
  writeFileSync(plan, `prune\t${release.version}\nprune\t${old}\n`);
  ok(spawnSync('/bin/bash', [running, '--from-file', release.tarball, '--sums', join(root, 'assets/SHA256SUMS')], {
    env: { ...process.env, HOME: dir, PATH: minimal }, encoding: 'utf8',
  }));
  expect(existsSync(running)).toBe(true);
  expect(existsSync(join(prefix, 'current/scripts/release/install.sh'))).toBe(true);
  expect(readFileSync(join(prefix, 'release-history'), 'utf8')).toBe(`${release.version}\n${old}\n`);
  expect(readFileSync(join(prefix, 'release.json'))).toEqual(metadata);
  expect(existsSync(plan)).toBe(false);
});
test('tarball checksum mismatch refuses before extraction or activation', () => {
  const dir = home(), tampered = join(root, 'tampered', basename(release.tarball)); mkdirSync(dirname(tampered));
  writeFileSync(tampered, Buffer.concat([readFileSync(release.tarball), Buffer.from('tampered')]));
  const result = install(dir, [], tampered); expect(result.status).not.toBe(0); expect(result.stderr).toContain('checksum');
  expect(existsSync(join(dir, '.golems/current'))).toBe(false);
});
test('checkout links require the opt-in; real skill and Codex directories survive', () => {
  const dir = home(), skills = join(dir, '.claude/skills'); mkdirSync(skills, { recursive: true });
  const checkout = join(dir, 'Gits/golems/skills/golem-powers/pr-loop'); symlinkSync(checkout, join(skills, 'pr-loop'));
  mkdirSync(join(skills, 'orc')); mkdirSync(join(dir, '.codex/skills'), { recursive: true });
  const result = install(dir); ok(result); expect(result.stdout).toContain('--replace-checkout-links');
  expect(readlinkSync(join(skills, 'pr-loop'))).toBe(checkout); expect(lstatSync(join(skills, 'orc')).isDirectory()).toBe(true);
  expect(lstatSync(join(dir, '.codex/skills')).isDirectory()).toBe(true);
  ok(install(dir, ['--replace-checkout-links']));
  expect(readlinkSync(join(skills, 'pr-loop'))).toContain('/current/skills/');
});
function repack(change) {
  const dir = join(root, `modified-${serial++}`), extracted = join(dir, 'payload'); mkdirSync(extracted, { recursive: true });
  execFileSync('tar', ['-xzf', release.tarball, '-C', extracted]); change(extracted);
  const tarball = join(dir, basename(release.tarball));
  execFileSync('tar', ['-czf', tarball, '-C', extracted, ...readdirSync(extracted)]);
  const sha = file => createHash('sha256').update(readFileSync(file)).digest('hex');
  const sums = join(dir, 'SHA256SUMS'); writeFileSync(sums, `${sha(tarball)}  ${basename(tarball)}\n${sha(join(extracted, 'MANIFEST.json'))}  MANIFEST.json\n`);
  return [tarball, sums];
}
test('per-file mismatch leaves the previous current and metadata intact', () => {
  const dir = home(); ok(install(dir)); const metadata = readFileSync(join(dir, '.golems/release.json'));
  const [tarball, sums] = repack(payload => writeFileSync(join(payload, 'scripts/pr-watch'), 'changed'));
  const result = install(dir, [], tarball, sums); expect(result.status).not.toBe(0); expect(result.stderr).toContain('checksum');
  expect(readFileSync(join(dir, '.golems/release.json'))).toEqual(metadata);
});
test('symlink archive entries and unmanifested payload files are refused', () => {
  for (const change of [payload => symlinkSync('/etc/passwd', join(payload, 'escape')), payload => writeFileSync(join(payload, 'unexpected'), 'extra')]) {
    const dir = home(), [tarball, sums] = repack(change), result = install(dir, [], tarball, sums);
    expect(result.status).not.toBe(0); expect(existsSync(join(dir, '.golems/current'))).toBe(false);
  }
});
test('custom prefix with spaces works and an in-progress install refuses cleanly', () => {
  const dir = home(), prefix = join(dir, 'custom prefix'); ok(install(dir, ['--prefix', prefix]));
  mkdirSync(join(prefix, '.install-lock'));
  const result = install(dir, ['--prefix', prefix]); expect(result.status).not.toBe(0); expect(result.stderr).toContain('another install'); expect(result.stderr).toContain(join(prefix, '.install-lock'));
  expect(existsSync(join(prefix, '.install-lock'))).toBe(true);
});
test('symlinked install and client directories refuse without touching their targets', () => {
  for (const path of ['.golems/releases', '.golems/bin', '.golems/release-prune-plan', '.claude/skills', '.agents/skills', '.codex']) {
    const dir = home(), target = join(dir, 'external'); mkdirSync(target); writeFileSync(join(target, 'sentinel'), 'untouched');
    mkdirSync(dirname(join(dir, path)), { recursive: true }); symlinkSync(target, join(dir, path));
    const result = install(dir); expect(result.status).not.toBe(0); expect(result.stderr).toContain('symlink');
    expect(readdirSync(target)).toEqual(['sentinel']); expect(readFileSync(join(target, 'sentinel'), 'utf8')).toBe('untouched');
  }
});
test('nightly publication workflow marks releases as prereleases', () => {
  expect(readFileSync(join(repo, '.github/workflows/golems-release.yml'), 'utf8')).toContain('--prerelease');
});
test('nightly paginates to newest created_at including stable releases, with optional API auth', () => {
  const fixture = join(root, 'network'), bin = join(fixture, 'bin'); mkdirSync(bin, { recursive: true });
  for (const file of readdirSync(join(root, 'assets'))) copyFileSync(join(root, 'assets', file), join(fixture, file));
  for (const tool of readdirSync(minimal).filter(tool => tool !== 'curl')) symlinkSync(join(minimal, tool), join(bin, tool));
  const tag = `v${release.version}`, entry = (tag_name, created_at, extra = {}) => ({ tag_name, created_at, published_at: '2099-01-01T00:00:00Z', draft: false, prerelease: true, body: 'escaped "tag_name": fake\n' + 'x'.repeat(4000), ...extra });
  // A full, deliberately stale first page; the newest published release is on page 2.
  writeFileSync(join(fixture, 'page1.json'), JSON.stringify([
    entry('v2026.10.14-abcdef0', '2026-10-14T00:00:00Z', { draft: true }),
    ...Array.from({ length: 99 }, () => entry('v2026.01.01-deadbee', '2026-01-01T00:00:00Z')),
  ]));
  writeFileSync(join(fixture, 'page2.json'), JSON.stringify([
    entry(tag, '2026-10-12T00:00:00Z', { prerelease: false, published_at: '2000-01-01T00:00:00Z' }),
    entry('v2026.10.15-abcdef0', '2026-10-15T00:00:00Z', { draft: true }),
  ]));
  writeFileSync(join(fixture, 'release.json'), JSON.stringify(entry(tag, '2026-10-12T00:00:00Z')));
  writeFileSync(join(bin, 'curl'), `#!/bin/sh
printf '%s\\n' "$@" >> "$FIXTURE/args"
while [ "$#" -gt 0 ]; do case "$1" in https://*) url=$1 ;; -o) shift; output=$1 ;; -w) shift ;; esac; shift; done
printf '%s\\n' "$url" >> "$FIXTURE/requests"
case "$url" in https://github.com/*) printf '302\\nhttps://release-assets.githubusercontent.com/fixture/%s' "$(basename "$url")"; exit ;; esac
case "$url" in *'?per_page='*) file=page\${url##*page=}.json ;; *'/tags/'*) file=release.json ;; *) file=$(basename "$url") ;; esac
cp "$FIXTURE/$file" "$output"
printf 200
`); chmodSync(join(bin, 'curl'), 0o755);
  for (const channel of ['nightly', tag]) {
    const dir = home(), started = performance.now();
    ok(spawnSync('/bin/sh', [installer, '--channel', channel], { env: { ...process.env, HOME: dir, PATH: bin, FIXTURE: fixture, GITHUB_TOKEN: 'fixture-token' }, encoding: 'utf8', timeout: 10_000 }));
    expect(performance.now() - started).toBeLessThan(10_000);
    expect(JSON.parse(readFileSync(join(dir, '.golems/release.json'))).channel).toBe(channel);
    expect(readlinkSync(join(dir, '.golems/current'))).toBe(`releases/${release.version}`);
  }
  const requests = readFileSync(join(fixture, 'requests'), 'utf8').trim().split('\n');
  expect(requests.filter(url => url.startsWith('https://release-assets.githubusercontent.com/'))).toHaveLength(6);
  expect(requests.filter(url => url.includes('?'))).toEqual([1, 2].map(page => `https://api.github.com/repos/EtanHey/golems/releases?per_page=100&page=${page}`));
  const args = readFileSync(join(fixture, 'args'), 'utf8');
  expect(args.split('Authorization: Bearer fixture-token').length - 1).toBe(4); // Two pages + two tag lookups; never asset hosts.
  writeFileSync(join(fixture, 'page1.json'), JSON.stringify(Array.from({ length: 100 }, () => entry(tag, '2026-10-12T00:00:00Z'))));
  writeFileSync(join(fixture, 'page2.json'), '[]');
  writeFileSync(join(fixture, 'requests'), '');
  const boundaryHome = home();
  ok(spawnSync('/bin/sh', [installer], { env: { ...process.env, HOME: boundaryHome, PATH: bin, FIXTURE: fixture }, encoding: 'utf8' }));
  expect(readFileSync(join(fixture, 'requests'), 'utf8').trim().split('\n').filter(url => url.includes('?'))).toEqual(
    [1, 2].map(page => `https://api.github.com/repos/EtanHey/golems/releases?per_page=100&page=${page}`));
  for (let page = 2; page <= 10; page++) copyFileSync(join(fixture, 'page1.json'), join(fixture, `page${page}.json`));
  writeFileSync(join(fixture, 'requests'), '');
  const cappedHome = home(), capped = spawnSync('/bin/sh', [installer], { env: { ...process.env, HOME: cappedHome, PATH: bin, FIXTURE: fixture }, encoding: 'utf8' });
  expect(capped.status).not.toBe(0); expect(capped.stderr).toContain('nightly release page cap (10) exceeded');
  expect(readFileSync(join(fixture, 'requests'), 'utf8').trim().split('\n')).toEqual(
    Array.from({ length: 10 }, (_, i) => `https://api.github.com/repos/EtanHey/golems/releases?per_page=100&page=${i + 1}`));
  expect(existsSync(join(cappedHome, '.golems/current'))).toBe(false);
  expect(existsSync(join(cappedHome, '.golems/.install-lock'))).toBe(false);
  writeFileSync(join(fixture, 'MANIFEST.json'), '{}');
  const dir = home(), refused = spawnSync('/bin/sh', [installer, '--channel', tag], { env: { ...process.env, HOME: dir, PATH: bin, FIXTURE: fixture }, encoding: 'utf8' });
  expect(refused.status).not.toBe(0); expect(refused.stderr).toContain('checksum');
  expect(existsSync(join(dir, '.golems/current'))).toBe(false);
});
for (const status of [403, 429]) {
  for (const host of ['api.github.com', 'github.com', 'objects.githubusercontent.com', 'release-assets.githubusercontent.com']) {
    test(`${host} HTTP ${status} identifies the refusing host and rate-limit guidance without activation`, () => {
      const dir = home(), bin = join(dir, 'bin'); mkdirSync(bin);
      for (const tool of readdirSync(minimal).filter(tool => tool !== 'curl')) symlinkSync(join(minimal, tool), join(bin, tool));
      writeFileSync(join(bin, 'curl'), `#!/bin/sh
while [ "$#" -gt 0 ]; do case "$1" in https://*) url=$1 ;; -o) shift; output=$1 ;; -w) shift ;; esac; shift; done
printf '%s\\n' "$url" >> "$HOME/requests"
case "$url" in
  https://"$REFUSING_HOST"/*) printf '%s' "$HTTP_STATUS" ;;
  https://api.github.com/*) printf '{"tag_name":"v2026.10.12-abcdef0","draft":false}' > "$output"; printf 200 ;;
  https://github.com/*) printf '302\\nhttps://%s/fixture/payload' "$REFUSING_HOST" ;;
esac
`); chmodSync(join(bin, 'curl'), 0o755);
      const result = spawnSync('/bin/sh', [installer, '--channel', 'v2026.10.12-abcdef0'], {
        env: { ...process.env, HOME: dir, PATH: bin, REFUSING_HOST: host, HTTP_STATUS: String(status), GITHUB_TOKEN: '' }, encoding: 'utf8',
      });
      expect(result.status).not.toBe(0);
      expect(result.stderr).toContain(host);
      expect(result.stderr).toContain(`HTTP ${status}`);
      expect(result.stderr).toContain(host === 'api.github.com' ? 'GitHub API' : 'asset download');
      expect(result.stderr).toContain('rate limit');
      expect(result.stderr).toContain('Wait');
      expect(result.stderr).toContain('GITHUB_TOKEN');
      const requests = readFileSync(join(dir, 'requests'), 'utf8').trim().split('\n');
      expect(new URL(requests.at(-1)).hostname).toBe(host);
      expect(requests).toHaveLength(host === 'api.github.com' ? 1 : host === 'github.com' ? 2 : 3);
      expect(existsSync(join(dir, '.golems/current'))).toBe(false);
      expect(existsSync(join(dir, '.golems/release.json'))).toBe(false);
      expect(existsSync(join(dir, '.golems/.install-lock'))).toBe(false);
    });
  }
}
test('redirects refuse non-GitHub hosts and HTTP before requesting the target', () => {
  for (const target of ['https://example.com/payload', 'http://github.com/payload', 'https://api.github.com@example.com/payload']) {
    const dir = home(), bin = join(dir, 'bin'); mkdirSync(bin);
    for (const tool of readdirSync(minimal).filter(tool => tool !== 'curl')) symlinkSync(join(minimal, tool), join(bin, tool));
    writeFileSync(join(bin, 'curl'), `#!/bin/sh
printf 'request\\n' >> "$HOME/requests"
printf '302\\n%s' "$REDIRECT_TARGET"
`); chmodSync(join(bin, 'curl'), 0o755);
    const result = spawnSync('/bin/sh', [installer], { env: { ...process.env, HOME: dir, PATH: bin, REDIRECT_TARGET: target }, encoding: 'utf8' });
    expect(result.status).not.toBe(0); expect(result.stderr).toContain('refusing download host');
    expect(readFileSync(join(dir, 'requests'), 'utf8')).toBe('request\n');
    expect(existsSync(join(dir, '.golems/current'))).toBe(false);
  }
});
test('truncated piped installer never executes setup or download side effects', () => {
  const script = readFileSync(installer, 'utf8');
  for (const marker of ['mkdir -p "$prefix"', 'download()', "printf 'golems %s installed"]) {
    const dir = home(), cut = script.indexOf(marker); expect(cut).toBeGreaterThan(0);
    spawnSync('/bin/sh', [], { input: script.slice(0, cut), env: { ...process.env, HOME: dir, PATH: minimal }, encoding: 'utf8' });
    expect(existsSync(join(dir, '.golems'))).toBe(false);
  }
});
test('manifest commit must match the filename tag SHA suffix even when checksums are valid', () => {
  const dir = home();
  const [tarball, sums] = repack(payload => {
    const path = join(payload, 'MANIFEST.json'), manifest = JSON.parse(readFileSync(path));
    manifest.commit = '0'.repeat(40); writeFileSync(path, JSON.stringify(manifest));
  });
  const result = install(dir, [], tarball, sums);
  expect(result.status).not.toBe(0); expect(result.stderr).toContain('manifest commit mismatch');
  expect(existsSync(join(dir, '.golems/current'))).toBe(false);
});
test('four upgrades retain current plus two previous releases and atomically replace directory links', () => {
  const dir = home(), versions = [release.version]; ok(install(dir));
  for (let i = 0; i < 3; i++) {
    writeFileSync(join(source, 'LICENSE'), `retention fixture ${i}\n`); git('add', 'LICENSE'); git('commit', '-m', `upgrade ${i}`);
    const next = buildRelease({ repo: source, out: join(root, `upgrade-${i}`) }); versions.push(next.version);
    ok(install(dir, [], next.tarball, join(dirname(next.tarball), 'SHA256SUMS')));
  }
  expect(readdirSync(join(dir, '.golems/releases')).sort()).toEqual(versions.slice(1).sort());
  expect(readlinkSync(join(dir, '.golems/current'))).toBe(`releases/${versions[3]}`);
  expect(existsSync(join(dir, '.golems/releases', versions[1], 'current'))).toBe(false);
});
test('preserve-releases keeps every prior release byte and mode while activating the verified next release', () => {
  const dir = home(), versions = [release.version]; ok(install(dir));
  const snapshot = version => {
    const root = join(dir, '.golems/releases', version), entries = [];
    const visit = path => {
      for (const name of readdirSync(path).sort()) {
        const at = join(path, name), rel = at.slice(root.length + 1), stat = lstatSync(at);
        if (stat.isSymbolicLink()) entries.push([rel, 'link', readlinkSync(at), stat.mode & 0o777]);
        else if (stat.isDirectory()) { entries.push([rel, 'dir', stat.mode & 0o777]); visit(at); }
        else entries.push([rel, 'file', createHash('sha256').update(readFileSync(at)).digest('hex'), stat.mode & 0o777]);
      }
    };
    visit(root); return entries;
  };
  const prior = new Map([[release.version, snapshot(release.version)]]);
  for (let i = 0; i < 3; i++) {
    writeFileSync(join(source, 'LICENSE'), `preserved release fixture ${i}\n`); git('add', 'LICENSE'); git('commit', '-m', `preserved upgrade ${i}`);
    const next = buildRelease({ repo: source, out: join(root, `preserved-upgrade-${i}`) }); versions.push(next.version);
    ok(install(dir, ['--preserve-releases'], next.tarball, join(dirname(next.tarball), 'SHA256SUMS')));
    expect(readlinkSync(join(dir, '.golems/current'))).toBe(`releases/${next.version}`);
    expect(JSON.parse(readFileSync(join(dir, '.golems/releases', next.version, 'MANIFEST.json'))).commit).toBe(next.commit);
    for (const version of versions.slice(0, -1)) {
      expect(snapshot(version)).toEqual(prior.get(version));
      expect(JSON.parse(readFileSync(join(dir, '.golems/releases', version, 'MANIFEST.json'))).version).toBe(version);
    }
    prior.set(next.version, snapshot(next.version));
  }
  expect(readdirSync(join(dir, '.golems/releases')).sort()).toEqual([...versions].sort());
});

function runtime(dir) {
  const bin = join(dir, 'runtime'); mkdirSync(bin);
  for (const name of readdirSync(minimal)) symlinkSync(join(minimal, name), join(bin, name));
  symlinkSync(realNode, join(bin, 'node'));
  symlinkSync(execFileSync('/usr/bin/which', ['python3'], { encoding: 'utf8' }).trim(), join(bin, 'python3'));
  const identity = join(bin, 'fixture-hostname.mjs');
  writeFileSync(identity, "import os from 'node:os'; import { syncBuiltinESMExports } from 'node:module'; os.hostname = () => 'fixture-m1'; syncBuiltinESMExports();\n");
  const env = { ...process.env, HOME: dir, CODEX_HOME: join(dir, '.codex'), PATH: bin, TMP_BLOCK_LEDGER: join(dir, 'ledger.jsonl'),
    NODE_OPTIONS: [process.env.NODE_OPTIONS, `--import=${pathToFileURL(identity).href}`].filter(Boolean).join(' '),
    RATCHET_SKILL_CONFIG: join(dir, 'fixture-parity-not-configured.json') };
  for (const key of ['WEAVE_ALLOW_TMP', 'PYTHONPATH', 'PYTHONHOME', 'GOLEM_ROLE', 'GOLEMS_WORKER', 'GOLEMS_HEAVY_SUITE_HELD']) delete env[key];
  return env;
}
const update = (dir, env, next) => {
  const wrapper = join(dir, '.golems/bin/golems-cli'), installed = existsSync(wrapper);
  return spawnSync(installed ? wrapper : '/bin/sh', [installed ? 'update' : installer, '--from-file', next.tarball, '--sums', join(dirname(next.tarball), 'SHA256SUMS')], { env, encoding: 'utf8' });
};
const hooks = (dir, env, flag) => spawnSync('node', [join(dir, '.golems/current/scripts/hooks/install-hooks.mjs'), '--host', 'client', '--source', join(dir, '.golems/current'), flag], { env, encoding: 'utf8' });
function designFixture(withCodex = true) {
  const dir = home(), env = runtime(dir), link = join(dir, '.cursor/skills/animate');
  symlinkSync(process.execPath, join(env.PATH, 'bun'));
  if (withCodex) mkdirSync(join(dir, '.codex/skills'), { recursive: true });
  const old = join(dir, '.golems/vendor/design-skills', 'a'.repeat(64), 'emilkowalski/animate');
  mkdirSync(old, { recursive: true });
  mkdirSync(dirname(link), { recursive: true });
  symlinkSync(old, link);
  return { dir, env, link, old };
}
function expectDesignPin(dir, link) {
  const target = readlinkSync(link);
  expect(target).not.toContain('a'.repeat(64));
  expect(readFileSync(join(target, '../../manifest.json'), 'utf8')).toBe(readFileSync(join(dir, '.golems/current/skills/vendor/manifest.json'), 'utf8'));
  expect(realpathSync(join(dir, '.codex/skills/animate'))).toBe(target);
}
test('design skills refresh from the installed release', () => {
  const { dir, env, link } = designFixture(false);
  ok(update(dir, env, release));
  expectDesignPin(dir, link);
}, 60_000);
test('design skills stay absent and silent without opt-in', () => {
  const dir = home(), result = install(dir);
  ok(result);
  expect(existsSync(join(dir, '.golems/vendor'))).toBe(false);
  for (const client of ['claude', 'codex', 'cursor']) expect(present([join(dir, '.' + client, 'skills/animate')])).toEqual([]);
  expect(result.stdout.trim().split('\n')).toHaveLength(5);
}, 60_000);
test('design skills repair on an already current release', () => {
  const { dir, env, link } = designFixture();
  renameSync(link, join(dir, 'saved-link'));
  ok(update(dir, env, release));
  renameSync(join(dir, 'saved-link'), link);
  const result = update(dir, env, release);
  ok(result);
  expect(result.stdout).toContain('already current');
  expectDesignPin(dir, link);
}, 60_000);
for (const fault of ['conflict', 'missing Bun']) test('design skills keep old links on ' + fault, () => {
  const { dir, env, link, old } = designFixture();
  const conflict = join(dir, '.codex/skills/frontend-design');
  if (fault === 'conflict') mkdirSync(conflict);
  const result = fault === 'conflict' ? update(dir, env, release) : install(dir);
  expect(result.status).toBe(80);
  expect(result.stderr).toMatch(fault === 'conflict' ? /vendor conflict.*frontend-design/ : /bun.*not found/);
  expect(result.stderr).toMatch(/release installed, but design skills were not refreshed.*bun .*repoint-skills\.mjs.* --source .* --vendor-skills --apply/);
  expect(readlinkSync(join(dir, '.golems/current'))).toBe('releases/' + release.version);
  expect(readlinkSync(link)).toBe(old);
  if (fault === 'conflict') expect(lstatSync(conflict).isDirectory()).toBe(true);
}, 60_000);
test('design skills failure still leaves a receipt for the new release', () => {
  const { dir, env } = designFixture();
  mkdirSync(join(dir, '.codex/skills/frontend-design'));
  expect(update(dir, env, release).status).toBe(80);
  const receipt = JSON.parse(readFileSync(join(dir, '.local/state/golems/install-receipts/golems/latest-skills-sync-release-channel.json')));
  expect(receipt.installed.embedded_commit).toBe(release.commit);
}, 60_000);
test('design skills keep the same links on a second sync-m1 pass', () => {
  const { dir, env, link } = designFixture();
  ok(update(dir, env, release));
  expectDesignPin(dir, link);
  const skills = join(dir, '.golems/current/skills/golem-powers');
  const args = [join(skills, 'golem-install/scripts/repoint-skills.mjs'), '--source', skills, '--vendor-skills'];
  const state = () => ['claude', 'codex', 'cursor'].map(client => {
    const entry = join(dir, '.' + client, 'skills/animate');
    return [readlinkSync(entry), lstatSync(entry).ino];
  });
  const before = state();
  for (const flags of [[], ['--apply']]) {
    ok(spawnSync('bun', [...args, ...flags], { env, encoding: 'utf8' }));
    expect(state()).toEqual(before);
  }
}, 60_000);
test('design skills failure preserves the Firecrawl exit and diagnostic', () => {
  const { dir, env } = outageFixture();
  symlinkSync(join(dir, '.golems/vendor/design-skills/old'), join(dir, '.claude/skills/animate'));
  const result = update(dir, env, release);
  expect(result.status).toBe(78);
  expect(result.stderr).toContain('design skills were not refreshed');
  expect(result.stderr).toContain('installed, but Firecrawl is down');
}, 60_000);
test('install.sh emits release receipt without node_modules, then clean status/parity permits LIVE', () => {
  const dir = home(), env = runtime(dir); ok(update(dir, env, release));
  const latest = join(dir, '.local/state/golems/install-receipts/golems/latest-skills-sync-release-channel.json');
  const initial = JSON.parse(readFileSync(latest));
  expect(initial.verdict).toBe('INSTALLED_NOT_ACTIVE'); expect(initial.install_source.mode).toBe('release-channel');
  expect(initial.installed.embedded_commit).toBe(release.commit);
  expect(initial.install_source.roots.some(r => r.path === join(dir, '.golems/bin'))).toBe(true);
  expect(existsSync(join(dir, '.golems/current/node_modules'))).toBe(false);
  ok(hooks(dir, env, '--apply'));
  const python = execFileSync('/usr/bin/which', ['python3'], { encoding: 'utf8' }).trim();
  rmSync(join(dir, 'runtime/python3'));
  writeFileSync(join(dir, 'runtime/python3'), `#!/bin/sh\ncase "$*" in *ratchet/installed-skills.py*) printf '%s\\n' '{"measurement":"live","host_identity_valid":true,"name_content_parity":true,"required_readable_valid":true}';; *) exec '${python}' "$@";; esac\n`, { mode: 0o755 });
  const next = upgrade(); ok(update(dir, env, next));
  const final = JSON.parse(readFileSync(latest));
  expect(final.verdict).toBe('LIVE');
  expect(final.installed.embedded_commit).toBe(next.commit);
});
test('release receipt fixture ignores an inherited unknown hosted-runner hostname', () => {
  const dir = home(), preload = join(dir, 'hosted-runner.cjs');
  writeFileSync(preload, "const os = require('node:os'); os.hostname = () => 'fv-az-hosted-runner'; require('node:module').syncBuiltinESMExports();\n");
  const previous = process.env.NODE_OPTIONS;
  let env;
  try {
    process.env.NODE_OPTIONS = [previous, `--require=${preload}`].filter(Boolean).join(' ');
    env = runtime(dir);
  } finally {
    if (previous === undefined) delete process.env.NODE_OPTIONS; else process.env.NODE_OPTIONS = previous;
  }
  ok(update(dir, env, release));
  const receipt = JSON.parse(readFileSync(join(dir, '.local/state/golems/install-receipts/golems/latest-skills-sync-release-channel.json')));
  expect(receipt.host).toMatchObject({ alias: 'm1-pro', hostname: 'fixture-m1' });
  expect(receipt.verdict).toBe('INSTALLED_NOT_ACTIVE');
});
function upgrade(change = () => {}) {
  writeFileSync(join(source, 'LICENSE'), `hook update ${serial++}\n`); change(); git('add', '.'); git('commit', '-m', 'hook update fixture');
  return buildRelease({ repo: source, out: join(root, `hooks-upgrade-${serial++}`) });
}
function hookEntry(at) {
  const st = lstatSync(at);
  return [st.mode, st.isSymbolicLink() ? readlinkSync(at) : st.isDirectory() ? readdirSync(at).sort().map(n => [n, hookEntry(join(at, n))]) : readFileSync(at).toString('base64')];
}
function hookState(dir) {
  return ['.claude/hooks', '.claude/settings.json', '.codex/hooks.json', '.codex/config.toml', '.golems/current', '.golems/release.json', '.golems/release-history'].map(p => hookEntry(join(dir, p)));
}
test('client hooks survive four release installs: verified pins, drift zero and no-token lease DENY in both clients', () => {
  const dir = home(), env = runtime(dir); ok(update(dir, env, release)); ok(hooks(dir, env, '--apply'));
  for (let i = 0; i < 3; i++) {
    const next = upgrade(); ok(update(dir, env, next));
    const status = hooks(dir, env, '--status'); ok(status); expect(status.stdout).toContain('drift=0');
    expect(readlinkSync(join(dir, '.claude/hooks/tmp-block'))).toBe(join(dir, '.golems/releases', next.version, 'skills/golem-powers/tmp-block'));
    const claude = JSON.parse(readFileSync(join(dir, '.claude/settings.json'))).hooks.PreToolUse.flatMap(g => g.hooks).find(h => h.command.includes('human-confirm-pretooluse')).command;
    const codex = JSON.parse(readFileSync(join(dir, '.codex/hooks.json'))).hooks.PreToolUse.flatMap(g => g.hooks).find(h => h.command.includes('human-confirm')).command;
    for (const command of [claude, codex]) {
      const denied = spawnSync('/bin/sh', ['-c', command], { env, encoding: 'utf8', input: JSON.stringify({ tool_name: 'Bash', cwd: dir, session_id: 'fixture', tool_input: { command: `git push --force-with-lease=refs/heads/topic:${'a'.repeat(40)} origin HEAD:refs/heads/topic` } }) });
      expect(denied.status).toBe(command === claude ? 2 : 0);
      expect(JSON.parse(denied.stdout).hookSpecificOutput.permissionDecision).toBe('deny');
      expect(denied.stdout + denied.stderr).not.toContain("couldn't run");
    }
  }
});
function outageFixture() {
  const dir = home(), runtimeEnv = runtime(dir);
  const { HOME, CODEX_HOME, PATH, RATCHET_SKILL_CONFIG, TMP_BLOCK_LEDGER } = runtimeEnv;
  const env = { HOME, CODEX_HOME, PATH, RATCHET_SKILL_CONFIG, TMP_BLOCK_LEDGER, TMPDIR: dir,
    NODE_OPTIONS: '--import=' + pathToFileURL(join(PATH, 'fixture-hostname.mjs')).href };
  ok(update(dir, env, release));
  ok(hooks(dir, env, '--apply'));
  const preload = join(dir, 'outage.mjs');
  writeFileSync(preload, `
    import child from 'node:child_process';
    import os from 'node:os';
    import { syncBuiltinESMExports } from 'node:module';
    const spawn = child.spawnSync;
    if (process.env.FAIL_RECEIPT && process.argv[1]?.endsWith('/skills-sync-receipt.mjs')) process.exit(1);
    if (process.env.CHECK_EXIT && process.argv[1]?.endsWith('/firecrawl-services.mjs')) process.exit(37);
    if (process.env.UNFINISHED && process.argv[1]?.endsWith('/install-hooks.mjs')) {
      process.on('exit', code => { if (code === 78) process.exitCode = 79; });
    }
    if (process.argv[1]?.endsWith('/install-hooks.mjs') || process.argv[1]?.endsWith('/firecrawl-services.mjs')) {
      const wait = Atomics.wait;
      let offset = 0;
      const now = Date.now;
      Date.now = () => now() + offset;
      Atomics.wait = (...args) => {
        if (args[3] !== 2000) return wait(...args);
        offset += 2000;
        return 'timed-out';
      };
    }
    if (process.env.STALE_MARKER && process.argv[1]?.endsWith('/install-hooks.mjs')) {
      const { writeFileSync } = await import('node:fs');
      writeFileSync(process.env.STALE_MARKER, '');
    }
    os.userInfo = () => ({ homedir: process.env.HOME, username: 'fixture' });
    child.spawnSync = (file, args, ...rest) => {
      if (file === 'scutil') return { status: 0, stdout: process.env.OTHER_HOST ? 'fixture' : 'Locals-MacBook-Pro' };
      if (file === '/usr/bin/curl') return { status: args.at(-1).endsWith('/ready') ? 1 : 0 };
      if (file.toLowerCase().includes('tailscale') || file.endsWith('launchctl') ||
          file === 'cargo' || file === 'npm') return { status: 1 };
      return spawn(file, args, ...rest);
    };
    syncBuiltinESMExports();
  `);
  env.NODE_OPTIONS += ' --import=' + pathToFileURL(preload).href;
  return { dir, env };
}
// The historical installer is a Git object absent from depth-one CI.
const shallow = execFileSync('git', ['rev-parse', '--is-shallow-repository'],
  { cwd: repo, env: { PATH: process.env.PATH, HOME: root }, encoding: 'utf8' }).trim() === 'true';
test.skipIf(shallow)('legacy outage releases its lock even when a skill move fails', () => {
  const { dir, env } = outageFixture();
  const legacy = join(dir, 'legacy.sh');
  writeFileSync(legacy, execFileSync('git', ['show', 'fce109c5ee116e67b7198db660362e94b53bf89a:scripts/release/install.sh'],
    { cwd: repo, env: { PATH: process.env.PATH, HOME: dir } }));
  const next = upgrade(), fault = join(dir, 'fault');
  mkdirSync(fault);
  rmSync(join(dir, '.claude/skills/pr-loop'));
  writeFileSync(join(fault, 'mv'), `#!/bin/sh
case "$2" in */skill-link) echo "skill move failed" >&2; exit 43 ;; esac
exec "$REAL_MV" "$@"
`, { mode: 0o755 });
  const result = spawnSync('/bin/sh', [legacy, '--from-file', next.tarball, '--sums', join(dirname(next.tarball), 'SHA256SUMS')],
    { encoding: 'utf8', env: { ...env, PATH: fault + ':' + env.PATH, REAL_MV: join(minimal, 'mv') } });
  expect(result.stderr).toContain('skill move failed');
  expect(result.status).not.toBe(0);
  expect(existsSync(join(dir, '.golems/.install-lock'))).toBe(false);
  expect(update(dir, { ...env, OTHER_HOST: '1' }, next).status).toBe(0);
}, 120_000);
test('link phase consumes only its outage markers before a failed reconciliation', () => {
  const dir = home(), lock = join(dir, '.install-lock'), work = join(dir, 'work');
  mkdirSync(lock);
  mkdirSync(work);
  writeFileSync(join(lock, 'other'), 'keep');
  writeFileSync(join(lock, 'firecrawl-unconfirmed'), '');
  writeFileSync(join(lock, 'firecrawl-down'), 'keep');
  const reconcile = () => spawnSync('/bin/sh', [installer, dir, work, 'false'], {
    env: { HOME: dir, PATH: minimal, GOLEMS_INSTALL_PHASE: 'reconcile-skills' }, encoding: 'utf8',
  });
  expect(reconcile().status).not.toBe(0); // No catalog in the work directory.
  expect(existsSync(join(lock, 'firecrawl-unconfirmed'))).toBe(false);
  for (const name of ['other', 'firecrawl-down']) expect(readFileSync(join(lock, name), 'utf8')).toBe('keep');
  writeFileSync(join(dir, 'empty'), '');
  symlinkSync(join(dir, 'empty'), join(lock, 'firecrawl-unconfirmed'));
  expect(reconcile().status).not.toBe(0);
  expect(readlinkSync(join(lock, 'firecrawl-unconfirmed'))).toBe(join(dir, 'empty'));
});
for (const stale of [false, true]) test.skipIf(shallow)(`Firecrawl outage on the first update keeps hooks and resumes publication (stale marker: ${stale})`, () => {
  const { dir, env } = outageFixture();
  const legacy = join(dir, 'legacy.sh');
  writeFileSync(legacy, execFileSync('git', ['show', 'fce109c5ee116e67b7198db660362e94b53bf89a:scripts/release/install.sh'],
    { cwd: repo, env: { PATH: process.env.PATH, HOME: dir } }));
  const next = upgrade();
  const lock = join(dir, '.golems/.install-lock');
  const result = spawnSync('/bin/sh', [legacy, '--from-file', next.tarball, '--sums', join(dirname(next.tarball), 'SHA256SUMS')],
    { encoding: 'utf8', env: stale ? { ...env, STALE_MARKER: join(lock, 'firecrawl-down') } : env });
  expect(result.stderr.trim().split('\n').at(-1)).toContain('installed, but Firecrawl is down');
  expect(result.status).toBe(78);
  expect(existsSync(lock)).toBe(false);
  expect(readlinkSync(join(dir, '.golems/current'))).toBe('releases/' + next.version);
  expect(readlinkSync(join(dir, '.claude/hooks/tmp-block'))).toContain('/releases/' + next.version + '/');
  const history = join(dir, '.golems/release-history');
  expect(readFileSync(history, 'utf8')).not.toContain(next.version);
  const retry = update(dir, { ...env, NODE_OPTIONS: env.NODE_OPTIONS.split(' ')[0] }, next);
  expect(retry.status).toBe(0);
  expect(readFileSync(history, 'utf8').split('\n')[0]).toBe(next.version);
  expect(retry.stdout).toContain('skills-sync receipt:');
}, 120_000);
test('current client retry requires Node for readiness', () => {
  const { dir, env } = outageFixture();
  expect(readFileSync(join(dir, '.golems/release-history'), 'utf8').split('\n')[0]).toBe(release.version);
  const agents = join(dir, 'Library/LaunchAgents');
  mkdirSync(agents, { recursive: true });
  const link = join(dir, '.claude/skills/pr-loop');
  for (const job of ['serve', 'mcp', 'watch']) {
    const plist = join(agents, `com.golems.firecrawl-${job}.plist`);
    writeFileSync(plist, '');
    rmSync(link);
    const result = update(dir, { ...env, PATH: minimal }, release);
    expect(readlinkSync(link)).toBe(join(dir, '.golems/current/skills/golem-powers/pr-loop'));
    expect(result.status).toBe(1);
    expect(result.stderr).toMatch(/readiness.*node/i);
    expect(result.stdout).not.toContain('already current');
    rmSync(plist);
  }
});
test('current client retry without a Firecrawl job needs no Node', () => {
  const { dir, env } = outageFixture();
  const agents = join(dir, 'Library/LaunchAgents');
  mkdirSync(agents, { recursive: true });
  writeFileSync(join(agents, 'com.golems.firecrawl-other.plist'), '');
  const result = update(dir, { ...env, PATH: minimal }, release);
  ok(result);
  expect(result.stdout).toContain('already current');
  expect(result.stdout).not.toContain('Firecrawl');
});
test('Firecrawl retry distinguishes a failed check and skips unmanaged hosts', () => {
  const { dir, env } = outageFixture();
  const failed = update(dir, { ...env, CHECK_EXIT: '1' }, release);
  expect(failed.status).toBe(37);
  expect(failed.stderr).toContain('readiness check failed (exit 37)');
  expect(failed.stderr).not.toContain('Firecrawl is down');
  ok(update(dir, { ...env, OTHER_HOST: '1' }, release));
});
for (const code of [78, 79]) test(`Firecrawl exit ${code} records the newly active release`, () => {
  const { dir, env } = outageFixture();
  const next = upgrade();
  const result = update(dir, code === 79 ? { ...env, UNFINISHED: '1' } : env, next);
  expect(result.status).toBe(code);
  expect(readlinkSync(join(dir, '.golems/current'))).toBe('releases/' + next.version);
  const latest = join(dir, '.local/state/golems/install-receipts/golems/latest-skills-sync-release-channel.json');
  expect(JSON.parse(readFileSync(latest)).installed.embedded_commit, result.stderr).toBe(next.commit);
});
test('receipt failure preserves the Firecrawl exit and active release', () => {
  const { dir, env } = outageFixture();
  const next = upgrade();
  const result = update(dir, { ...env, FAIL_RECEIPT: '1' }, next);
  expect(result.status).toBe(78);
  expect(readlinkSync(join(dir, '.golems/current'))).toBe('releases/' + next.version);
  expect(result.stderr).toContain('SKILLS-SYNC RECEIPT FAILED (install succeeded)');
  expect(result.stderr.trim().split('\n').at(-1)).toBe('installed, but Firecrawl is down');
});
test('Firecrawl unfinished departure leaves committed hooks and a distinct error', () => {
  const { dir, env } = outageFixture();
  const next = upgrade();
  const result = update(dir, { ...env, UNFINISHED: '1' }, next);
  expect(result.status).toBe(79);
  expect(result.stderr.trim().split('\n').at(-1)).toContain('no replacement confirmed');
  expect(readlinkSync(join(dir, '.claude/hooks/tmp-block'))).toContain('/releases/' + next.version + '/');
});
test('Firecrawl outage fails updates and retries after committing client hooks', () => {
  const { dir, env } = outageFixture();
  const next = upgrade();
  for (let i = 0; i < 2; i++) {
    const result = update(dir, env, next);
    expect(result.stderr.trim().split('\n').at(-1)).toContain('installed, but Firecrawl is down');
    expect(result.status).toBe(78);
    expect(result.stdout).not.toContain('skills-sync receipt: LIVE');
    expect(readlinkSync(join(dir, '.golems/current'))).toBe('releases/' + next.version);
    expect(readlinkSync(join(dir, '.claude/hooks/tmp-block'))).toContain('/releases/' + next.version + '/');
    expect(readFileSync(join(dir, '.golems/release-history'), 'utf8').split('\n')[0]).toBe(next.version);
  }
}, 120_000);

test('failed client reinstallation restores previous current, receipts and partially rewritten hooks', () => {
  const dir = home(), env = runtime(dir); ok(update(dir, env, release)); ok(hooks(dir, env, '--apply'));
  writeFileSync(join(dir, '.codex/config.toml'), 'model = "synthetic-pre-scrub"\n');
  // Commands name the current link, so a release change alone leaves hooks.json as is;
  // a compact layout makes this install rewrite it before the late failure.
  const hooksJson = join(dir, '.codex/hooks.json');
  writeFileSync(hooksJson, JSON.stringify(JSON.parse(readFileSync(hooksJson, 'utf8'))));
  const at = join(source, 'scripts/hooks/codex-hooks-install.mjs'), original = readFileSync(at, 'utf8');
  const next = upgrade(() => writeFileSync(at, original.replace('renameSync(stage, plan.at);', "renameSync(stage, plan.at); throw new Error('fixture: late Codex failure');")));
  const before = hookState(dir), result = update(dir, env, next);
  expect(result.status).not.toBe(0); expect(result.stderr).toContain('late Codex failure');
  expect(hookState(dir)).toEqual(before);
  const status = hooks(dir, env, '--status');
  expect(status.status).toBe(1);
  expect(status.stdout).toContain('codex env-scrub=missing');
  expect(status.stdout).toContain('settings-drift=1');
  writeFileSync(at, original); git('add', '.'); git('commit', '-m', 'restore fixture installer');
});
test('client update without Node refuses and preserves release and hooks', () => {
  const dir = home(), env = runtime(dir); ok(update(dir, env, release)); ok(hooks(dir, env, '--apply'));
  const before = hookState(dir), result = update(dir, { ...env, PATH: minimal }, upgrade());
  expect(result.status).not.toBe(0); expect(result.stderr).toContain('node');
  expect(hookState(dir)).toEqual(before);
});
test('a release without rollback support cannot update an existing client hook install', () => {
  const dir = home(), env = runtime(dir); ok(update(dir, env, release)); ok(hooks(dir, env, '--apply'));
  const before = hookState(dir), [tarball, sums] = repack(payload => {
    const at = join(payload, 'scripts/hooks/release-hooks.mjs');
    writeFileSync(at, readFileSync(at, 'utf8').replace('export const CLIENT_INSTALL_PROTOCOL = 1;', ''));
    const manifestPath = join(payload, 'MANIFEST.json'), manifest = JSON.parse(readFileSync(manifestPath));
    manifest.files.find(r => r.path === 'scripts/hooks/release-hooks.mjs').sha256 = createHash('sha256').update(readFileSync(at)).digest('hex');
    writeFileSync(manifestPath, JSON.stringify(manifest));
  });
  // A fresh prefix with an existing client HOME must also enforce the protocol.
  const result = spawnSync('/bin/sh', [installer, '--prefix', join(dir, 'other-prefix'), '--from-file', tarball, '--sums', sums], { env, encoding: 'utf8' });
  expect(result.status).not.toBe(0); expect(result.stderr).toContain('rollback protocol');
  expect(hookState(dir)).toEqual(before);
});

test('release tarball ships Vercel policy and budget helper with original bytes', () => {
  for (const path of ['standards/vercel-deploys.md', 'scripts/vercel-budget.mjs']) {
    const contents = execFileSync('tar', ['-xOzf', release.tarball, path]);
    expect(contents).toEqual(readFileSync(join(repo, path)));
  }
});
