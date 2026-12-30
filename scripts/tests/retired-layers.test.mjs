import { afterAll, expect, test } from 'bun:test';
import { spawnSync } from 'node:child_process';
import { copyFileSync, mkdirSync, mkdtempSync, readFileSync, realpathSync, rmSync, symlinkSync, writeFileSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { dirname, join, resolve } from 'node:path';

const repo = resolve(import.meta.dir, '../..'), script = join(repo, 'scripts/sync/retired-layers.mjs');
const root = realpathSync(mkdtempSync(join(tmpdir(), 'retired-layers-')));
afterAll(() => rmSync(root, { recursive: true, force: true }));
let serial = 0;
const folder = () => { const dir = join(root, String(serial++)); mkdirSync(dir); return dir; };
const file = (path, text = '') => { mkdirSync(dirname(path), { recursive: true }); writeFileSync(path, text); };
const link = (target, path) => { mkdirSync(dirname(path), { recursive: true }); symlinkSync(target, path); };
const check = (flag, dir, at = script) => spawnSync('node', [at, flag, dir], { encoding: 'utf8' });
const lines = result => result.stdout.trimEnd().split('\n');
function copyMatcher(tree) {
  const relative = 'scripts/hooks/retired-hooks.mjs';
  file(join(tree, relative), readFileSync(join(repo, relative)));
}

test('names everything of the layer that is left, with its path and what to do, and removes nothing', () => {
  const home = folder(), at = path => join(home, path);
  link(at('Gits/golems/skills/golem-powers/cmux'), at('.claude/skills/cmux'));
  link(at('Gits/golems/skills/golem-powers/cmux-agents'), at('.agents/skills/cmux-agents'));
  link(at('.agents/skills'), at('.codex/skills'));
  file(at('.cursor/skills/cmux/SKILL.md')); file(at('.gemini/skills/cmux/SKILL.md'));
  link('../../../.agents/skills/cmux', at('.gemini/config/skills/cmux'));
  file(at('.golems/skills/golem-powers/cmux/SKILL.md'));
  file(at('bin/cmux')); link(at('opt/homebrew/Cellar/cmuxlayer/1.0/bin/cmuxlayer'), at('opt/homebrew/bin/cmuxlayer'));
  file(at('Library/LaunchAgents/com.cmuxlayer.resource-guard.plist'));
  mkdirSync(at('Applications/cmux.app'), { recursive: true });
  file(at('opt/homebrew/Cellar/cmuxlayer/1.0/bin/cmuxlayer'));
  // Neighbours that are not the layer's.
  file(at('bin/cmux-notes')); file(at('.claude/skills/pr-loop/SKILL.md'));
  const result = check('--home', home);
  expect(result.stderr).toBe(''); expect(result.status).toBe(1);
  // The Codex root is a link to the agents root, so its link is one thing with one line.
  expect(lines(result).map(line => line.match(/^.*? (\/.*?): (.+)$/).slice(1))).toEqual([
    ['.claude/skills/cmux', 'link to '], ['.agents/skills/cmux-agents', 'link to '],
    ['.cursor/skills/cmux', 'not a link'], ['.gemini/skills/cmux', 'not a link'],
    ['.gemini/config/skills/cmux', 'delete the link'], ['.golems/skills/golem-powers/cmux', 'not a link'],
    ['bin/cmux', 'move it to the Trash'], ['opt/homebrew/bin/cmuxlayer', 'goes with its Homebrew formula'],
    ['Library/LaunchAgents/com.cmuxlayer.resource-guard.plist', 'run launchctl bootout gui/'],
    ['Applications/cmux.app', 'quit it'], ['opt/homebrew/Cellar/cmuxlayer', 'run brew uninstall cmuxlayer'],
  ].map(([path, advice]) => [at(path), expect.stringContaining(advice)]));
  expect(check('--home', home).stdout).toBe(result.stdout);
});
test('reports a retired hook file and registration independently', () => {
  const home = folder(), script = join(home, '.claude/hooks/cmux_session_start.py');
  const settings = join(home, '.claude/settings.json');
  const save = command => file(settings, JSON.stringify({ hooks: { SessionStart: [{ hooks: [{ type: 'command', command }] }] } }));
  save(`python3 -B "${script}" private-argument`);
  const registered = check('--home', home);
  expect(registered.status).toBe(1);
  expect(registered.stdout).toContain(settings);
  expect(registered.stdout).toContain('cmux_session_start.py');
  expect(registered.stdout).not.toContain('private-argument');
  save(`echo ${script}`);
  expect(check('--home', home).status).toBe(0);
  file(script, 'untouched');
  expect(check('--home', home).stdout).toContain(`${script}: move it to the Trash`);
  expect(readFileSync(script, 'utf8')).toBe('untouched');
});
test('settings errors are visible without quoting settings', () => {
  for (const malformed of [true, false]) {
    const home = folder();
    const settings = join(home, '.claude/settings.json');
    if (malformed) file(settings, 'private-value');
    else mkdirSync(settings, { recursive: true });
    const result = check('--home', home);
    expect(result.status).toBe(1);
    expect(result.stdout).toContain(settings);
    expect(result.stdout + result.stderr).not.toContain('private-value');
  }
});
test('exits 0 on a home without the layer', () => {
  const home = folder(); file(join(home, '.claude/skills/pr-loop/SKILL.md'));
  const result = check('--home', home);
  expect(result.status).toBe(0); expect(lines(result)).toEqual(['retired layers: nothing left']);
});
test('a layer retires by its entry in the list alone, agent definitions included', () => {
  const tree = folder(), home = folder(), list = join(tree, 'standards/retired-layers.json');
  file(list, JSON.stringify({ schema: 1, layers: [{ name: 'demo', skills: ['demo'], agents: ['demo-helper'],
    programs: [], launchJobs: [], apps: [], formulae: [] }] }));
  const copy = join(tree, 'scripts/sync/retired-layers.mjs'); file(copy); copyFileSync(script, copy);
  copyMatcher(tree);
  file(join(home, '.claude/agents/demo-helper.md')); file(join(home, '.claude/skills/cmux/SKILL.md'));
  expect(lines(check('--home', home, copy))).toEqual([expect.stringContaining(join(home, '.claude/agents/demo-helper.md'))]);
});
test('an agent definition gets the advice a skill gets: a link says where it points, a file may be your own', () => {
  const home = folder(), at = path => join(home, path);
  link(at('gone.md'), at('.claude/agents/orc-helper.md')); file(at('.codex/agents/orc-helper.toml'));
  expect(lines(check('--home', home))).toEqual([
    `agent definition ${at('.claude/agents/orc-helper.md')}: link to ${at('gone.md')}; delete the link if you do not want it`,
    `agent definition ${at('.codex/agents/orc-helper.toml')}: not a link; look inside, then delete it if it is an old copy and not your own`,
  ]);
});
test('this checkout is clean; a tree that brings a retired skill back fails', () => {
  expect(check('--tree', repo).stdout).toBe('retired layers: nothing left\n');
  const tree = folder(), catalog = names => file(join(tree, 'skills/catalog.json'), JSON.stringify({ schema: 1, roots: { claude: names, agents: [] } }));
  catalog(['pr-loop']); expect(check('--tree', tree).status).toBe(0);
  catalog(['pr-loop', 'cmux']);
  let result = check('--tree', tree);
  expect(result.status).toBe(1); expect(result.stdout).toContain('roots.claude');
  catalog(['pr-loop']); file(join(tree, 'skills/golem-powers/cmux-agents/SKILL.md'));
  result = check('--tree', tree);
  expect(result.status).toBe(1); expect(result.stdout).toContain('skills/golem-powers/cmux-agents');
});
test('a document or agent definition that sends an agent to a retired tool fails, by file and line', () => {
  const tree = folder(), at = path => join(tree, path);
  file(at('skills/catalog.json'), JSON.stringify({ schema: 1, roots: { claude: [], agents: [] } }));
  // The repository's name, a path, evals and an allowed place are not a tool an agent is sent to.
  file(at('skills/golem-powers/pr-loop/SKILL.md'), 'cmuxlayer PR #21; in `cmuxlayer`; skills/cmux-agents/SKILL.md; t3_thread_send; preview_wait_for\n');
  file(at('skills/golem-powers/pr-loop/evals/results/old.md'), 'read_screen\n');
  file(at('skills/golem-powers/claude-desktop-research/SKILL.md'), 'cmux `spawn_agent`\n');
  expect(check('--tree', tree).stdout).toBe('retired layers: nothing left\n');
  file(at('skills/golem-powers/orc/SKILL.md'), '# orc\nOpen a cmux pane for the worker.\nUse `/cmux-agents`.\nInvoke /cmux.\nRun cmuxlayer doctor.\n');
  file(at('skills/golem-powers/orc/agents/helper.md'), 'tools: mcp__cmuxlayer__list_agents\n');
  file(at('.claude/agents/demo.md'), 'Then call `read_screen({agent_id})`.\n');
  const result = check('--tree', tree);
  expect(result.status).toBe(1);
  expect(lines(result).map(line => line.split(' belongs')[0])).toEqual([
    'tool word .claude/agents/demo.md:1: read_screen',
    'tool word skills/golem-powers/orc/SKILL.md:2: cmux',
    'tool word skills/golem-powers/orc/SKILL.md:3: /cmux-agents',
    'tool word skills/golem-powers/orc/SKILL.md:4: /cmux',
    'tool word skills/golem-powers/orc/SKILL.md:5: cmuxlayer doctor',
    'tool word skills/golem-powers/orc/agents/helper.md:1: mcp__cmuxlayer',
  ]);
});
test('broken copy: a check that forgets the agents root misses a link', () => {
  const home = folder(); link(join(home, 'gone'), join(home, '.agents/skills/cmux'));
  expect(check('--home', home).status).toBe(1);
  const tree = folder(), copy = join(tree, 'scripts/sync/retired-layers.mjs'), text = readFileSync(script, 'utf8');
  const broken = text.replace("'.agents/skills', ", '');
  expect(broken).not.toBe(text);
  file(copy, broken); file(join(tree, 'standards/retired-layers.json'), readFileSync(join(repo, 'standards/retired-layers.json'), 'utf8'));
  copyMatcher(tree);
  expect(check('--home', home, copy).status).toBe(0);
});
test('a folder that does not exist, or a file, is an error and never "nothing left"', () => {
  const text = join(root, 'a-file'); file(text);
  for (const flag of ['--home', '--tree']) for (const at of [join(root, 'missing'), text, join(text, 'below')]) {
    const result = check(flag, at);
    expect(result.status).toBe(2); expect(result.stdout).toBe('');
    expect(result.stderr).toBe(`retired-layers: ${at} is not a folder\n`);
  }
});
test('only for the three clients the installer visits does the advice name the installer', () => {
  const home = folder(), roots = ['.claude', '.agents', '.codex', '.cursor', '.gemini', '.golems'];
  for (const name of roots) link(join(home, 'gone'), join(home, name, 'skills/cmux'));
  const found = lines(check('--home', home)); expect(found).toHaveLength(roots.length);
  expect(found.map(line => line.includes('the golems install removes it'))).toEqual([true, true, true, false, false, false]);
  for (const line of found) expect(line).toContain('delete the link');
});
test("the retired layer's launch calls are replaced, and its two general rules stand where a lead dispatches", () => {
  const skill = path => readFileSync(join(repo, 'skills/golem-powers', path), 'utf8');
  for (const name of ['ab-compare', 'live-eval']) {
    const text = skill(`skill-creator/workflows/${name}.md`);
    expect(text).toContain('`delegate_task`'); expect(text).not.toMatch(/^spawn-agent |cmux `read_screen`/m);
  }
  const dispatch = skill('large-plan/SKILL.md').split('## Before every dispatch')[1].split('\n### ')[0];
  expect(dispatch).toContain('Tell every active worker in one line when its context changed or a skill it uses had a critical edit.');
  expect(dispatch).toContain('Start agents that store memory at least 10 seconds apart.');
});
test('an unknown argument is refused, never read as this Mac', () => {
  for (const args of [['--home'], ['--hme', root], ['--home', root, 'x']]) {
    expect(spawnSync('node', [script, ...args], { encoding: 'utf8' }).status).toBe(2);
  }
});
