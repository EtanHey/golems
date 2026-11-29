import { test } from 'node:test';
import assert from 'node:assert/strict';
import { mkdirSync, mkdtempSync, writeFileSync, readFileSync, readlinkSync, symlinkSync, existsSync, rmSync } from 'node:fs';
import { resolve, join } from 'node:path';
import { execFileSync, spawnSync } from 'node:child_process';
import { linkMissing } from '../../skills/golem-powers/golem-install/scripts/repoint-skills.mjs';
import { buildSkillsReceipt, snapshotSkills } from '../lib/skills-sync-receipt.mjs';

const roots = ['.claude/skills', '.agents/skills', '.codex/skills'];
function fixture(fn, mirror = false) {
  mkdirSync('docs.local', { recursive: true });
  const home = mkdtempSync(resolve('docs.local/catalog-links-'));
  const source = join(home, 'Gits/golems'), sourceReal = join(source, 'skills/golem-powers');
  const catalog = { schema: 1, roots: { claude: ['demo', 'new-skill'], agents: ['demo', 'new-skill'] } };
  const git = (...args) => execFileSync('git', ['-C', source, '-c', 'user.name=Fixture', '-c', 'user.email=fixture@example.com', ...args], { encoding: 'utf8' }).trim();
  for (const name of catalog.roots.agents) {
    mkdirSync(join(sourceReal, name), { recursive: true }); writeFileSync(join(sourceReal, name, 'SKILL.md'), name);
  }
  writeFileSync(join(source, 'skills/catalog.json'), JSON.stringify(catalog));
  git('init', '-q'); git('add', '.'); git('commit', '-qm', 'fixture');
  for (const root of roots) {
    if (mirror && root === roots[2]) { mkdirSync(join(home, '.codex')); symlinkSync('../.agents/skills', join(home, root)); continue; }
    mkdirSync(join(home, root), { recursive: true }); symlinkSync(join(sourceReal, 'demo'), join(home, root, 'demo'));
  }
  const parity = { command: 'fixture parity', exit: 0, pass: true, measurement: 'live' };
  const build = () => buildSkillsReceipt({ mode: 'checkout', source, alias: 'mbp',
    owner: { command: 'fixture --status', exit: 0, drift: false, settings_drift: false }, parity,
    snapshot: snapshotSkills({ mode: 'checkout', source, home }) });
  const link = (apply = true) => linkMissing({ home, sourceReal, catalog, apply });
  try { fn({ home, source, sourceReal, catalog, build, link }); } finally { rmSync(home, { recursive: true, force: true }); }
}

function parityCLI({ home, sourceReal }) {
  return spawnSync('python3', ['-B', '-c', `
import copy, hashlib, importlib.util, json, sys, subprocess
from pathlib import Path
from unittest.mock import patch
spec=importlib.util.spec_from_file_location('parity', sys.argv[1]); p=importlib.util.module_from_spec(spec); spec.loader.exec_module(p)
pins=[{key:hashlib.sha256((label+key).encode()).hexdigest() for key in ('machine','hostname','home')} for label in ('local','remote')]
with patch.object(p,'observed_identity',return_value=pins[0]), patch.object(Path,'home',return_value=Path(sys.argv[2])):
    left=p.inventory()
right=copy.deepcopy(left); right['identity']=pins[1]
for root in p.ROOTS:
    files=p.content_files(Path(sys.argv[3])/'new-skill',skill_prefix='new-skill/')
    right['roots'][root]['entries']['new-skill']=dict(kind='symlink',exists=True,normalized_target='$HOME/release/new-skill',skill_sha256=files['SKILL.md']['sha256'],files=files,internal_skills={})
required=dict(schema=2,identities=pins,roots={root:dict(readable=['demo','new-skill'],allow_broken=[],allow_empty=[],target_aliases={}) for root in p.ROOTS})
paths=[Path(sys.argv[2])/name for name in ('left.json','right.json','required.json')]
for at,data in zip(paths,(left,right,required)): at.write_text(json.dumps(data))
r=subprocess.run([sys.executable,'-B',sys.argv[1],'--left',str(paths[0]),'--right',str(paths[1]),'--requirements',str(paths[2])],capture_output=True,text=True)
print(r.stdout,end=''); print(r.stderr,end='',file=sys.stderr); sys.exit(r.returncode)
`, resolve('scripts/ratchet/installed-skills.py'), home, sourceReal], { encoding: 'utf8' });
}

for (const mirror of [false, true]) test(`new catalog skill gates receipt and links without changing Codex shape (mirror=${mirror})`, () => fixture(({ home, sourceReal, build, link }) => {
  writeFileSync(join(home, '.claude/settings.json'), '{}');
  const beforeParity = parityCLI({ home, sourceReal });
  assert.equal(beforeParity.status, 1, beforeParity.stderr);
  assert.match(beforeParity.stderr, /new-skill: host 0 name missing/);
  const before = build();
  assert.equal(before.verdict, 'INSTALLED_NOT_ACTIVE');
  assert.match(before.reasons.join('\n'), /new-skill: host 0 name missing/);
  console.log(`catalog fixture mirror=${mirror}: BEFORE parity FAIL (new-skill: host 0 name missing), receipt ${before.verdict}`);
  assert.equal(link(false).linked, mirror ? 2 : 3);
  assert.equal(existsSync(join(home, roots[0], 'new-skill')), false);
  assert.equal(link().linked, mirror ? 2 : 3);
  for (const root of roots) assert.equal(readFileSync(join(home, root, 'new-skill/SKILL.md'), 'utf8'), 'new-skill');
  assert.equal(readlinkSync(join(home, roots[2], ...(mirror ? [] : ['new-skill']))), mirror ? '../.agents/skills' : join(home, roots[1], 'new-skill'));
  const afterParity = parityCLI({ home, sourceReal });
  assert.equal(afterParity.status, 0, afterParity.stderr);
  assert.equal(JSON.parse(afterParity.stdout).name_content_parity, true);
  assert.equal(build().verdict, 'LIVE'); assert.equal(link().linked, 0);
  console.log(`catalog fixture mirror=${mirror}: AFTER parity PASS, receipt LIVE, repeat linked=0`);
}, mirror));
for (const kind of ['directory', 'foreign', 'dangling']) test(`never overwrites ${kind}; preflight stops all linking`, () => fixture(({ home, link }) => {
  const at = join(home, roots[1], 'new-skill');
  if (kind === 'directory') mkdirSync(at);
  else symlinkSync(kind === 'foreign' ? home : join(home, 'absent'), at);
  assert.throws(() => link(), /new-skill.*existing entry/);
  assert.equal(existsSync(join(home, roots[0], 'new-skill')), false);
  if (kind !== 'directory') assert.equal(readlinkSync(at), kind === 'foreign' ? home : join(home, 'absent'));
}));
test('app-managed namespaces and noncatalog skills remain untouched', () => fixture(({ home, link }) => {
  for (const [root, name] of [[roots[0], 'synced'], [roots[2], '.system']]) {
    const at = join(home, root, name); symlinkSync(join(home, 'app-owned-absent'), at);
  }
  mkdirSync(join(home, roots[1], 'foreign'));
  link();
  for (const [root, name] of [[roots[0], 'synced'], [roots[2], '.system']]) assert.equal(readlinkSync(join(home, root, name)), join(home, 'app-owned-absent'));
  assert.equal(existsSync(join(home, roots[1], 'foreign')), true);
}));

test('per-client catalog does not install agents-only skills in Claude', () => fixture(({ home, source, catalog, link, build }) => {
  catalog.roots.claude = ['demo'];
  writeFileSync(join(source, 'skills/catalog.json'), JSON.stringify(catalog));
  assert.equal(link().linked, 2);
  assert.equal(existsSync(join(home, roots[0], 'new-skill')), false);
  assert.equal(build().verdict, 'LIVE');
}));
