#!/usr/bin/env node
// What is still here of a layer in standards/retired-layers.json? Read-only: it removes and starts nothing.
//   retired-layers.mjs [--home <folder>]   this Mac; exit 1 if anything is left. With --home, the system
//                                          folders (/opt/homebrew, /Applications, ...) are read below it too.
//   retired-layers.mjs --tree <checkout>   exit 1 if a retired skill is back in the folder or the catalog, or a
//                                          skill document or agent definition names one of the layer's toolWords
//                                          outside the places in toolWordsAllowed.
import { lstatSync, readFileSync, readdirSync, readlinkSync, realpathSync, statSync } from 'node:fs';
import { homedir } from 'node:os';
import { join } from 'node:path';

const INSTALLER_ROOTS = ['.claude/skills', '.agents/skills', '.codex/skills'];
const SKILL_ROOTS = [...INSTALLER_ROOTS, '.cursor/skills', '.gemini/skills', '.gemini/config/skills', '.golems/skills', '.golems/skills/golem-powers'];
const AGENT_ROOTS = ['.claude/agents', '.agents/agents', '.codex/agents', '.cursor/agents', '.gemini/agents'];
const HOME_PROGRAMS = ['bin', '.local/bin', '.bun/bin', '.golems/bin'];
const SYSTEM_PROGRAMS = ['opt/homebrew/bin', 'usr/local/bin'];
const CELLARS = ['opt/homebrew/Cellar', 'usr/local/Cellar'];

const entry = path => {
  try { return lstatSync(path); }
  catch (error) { if (['ENOENT', 'ENOTDIR'].includes(error.code)) return null; throw error; }
};

async function onMac(layers, home, system) {
  const left = [], seen = new Set();
  const look = (what, root, name, advice) => {
    const path = join(root, name), found = entry(path);
    if (!found) return;
    // One skill root is often a link to another: name each thing once.
    const real = join(realpathSync(root), name);
    if (seen.has(real)) return;
    seen.add(real);
    left.push(`${what} ${path}: ${advice(path, found)}`);
  };
  const linkAdvice = root => (path, found) => !found.isSymbolicLink()
    ? 'not a link; look inside, then delete it if it is an old copy and not your own'
    : `link to ${readlinkSync(path)}; ${INSTALLER_ROOTS.includes(root)
      ? 'the golems install removes it if that is a golems checkout or release, else delete the link if you do not want it'
      : 'delete the link if you do not want it'}`;
  const dir = join(home, '.claude/hooks'), settings = join(home, '.claude/settings.json');
  const names = new Set(layers.flatMap(layer => layer.hooks ?? []));
  for (const name of names) look('hook file', dir, name, () => 'move it to the Trash');
  if (entry(settings)) {
    const { retiredScript } = await import('../hooks/install-hooks.mjs');
    try {
      const { hooks } = JSON.parse(readFileSync(settings, 'utf8'));
      for (const groups of Object.values(hooks ?? {})) for (const group of groups) {
        for (const handler of group.hooks) {
          const name = retiredScript(handler.command, dir, names);
          if (name) left.push(`hook registration ${settings}: run the hook installer with --apply to remove ${name}`);
        }
      }
    } catch {
      left.push(`settings ${settings}: cannot read or parse hook settings; check permissions and JSON`);
    }
  }
  for (const layer of layers) {
    for (const root of SKILL_ROOTS) for (const name of layer.skills) look('skill', join(home, root), name, linkAdvice(root));
    for (const root of AGENT_ROOTS) for (const name of layer.agents) for (const type of ['.md', '.toml']) {
      look('agent definition', join(home, root), name + type, linkAdvice(root));
    }
    for (const root of [...HOME_PROGRAMS.map(dir => join(home, dir)), ...SYSTEM_PROGRAMS.map(dir => join(system, dir))]) {
      for (const name of layer.programs) look('program', root, name, (path, found) =>
        found.isSymbolicLink() && readlinkSync(path).includes('/Cellar/') ? 'goes with its Homebrew formula' : 'move it to the Trash');
    }
    for (const root of [join(home, 'Library/LaunchAgents'), join(system, 'Library/LaunchAgents'), join(system, 'Library/LaunchDaemons')]) {
      for (const name of layer.launchJobs) look('launch job', root, `${name}.plist`, path =>
        `run launchctl bootout ${path.includes('LaunchDaemons') ? 'system' : 'gui/$(id -u)'}/${name}, then move it to the Trash`);
    }
    for (const root of [join(system, 'Applications'), join(home, 'Applications')]) {
      for (const name of layer.apps) look('app', root, name, () => 'quit it, then move it to the Trash');
    }
    for (const root of CELLARS) for (const name of layer.formulae) {
      look('formula', join(system, root), name, () => `run brew uninstall ${name}`);
    }
  }
  return left;
}

const under = (tree, dir) => entry(join(tree, dir)) ? readdirSync(join(tree, dir), { recursive: true }).map(name => `${dir}/${name}`) : [];

// Evals, tests and fixtures are not read by an agent at work.
const documents = tree => [
  ...under(tree, 'skills/golem-powers').filter(path => !/\/(evals|tests|fixtures|node_modules)\//.test(path)),
  ...['.claude/agents', 'templates/gemini/agents'].flatMap(dir => under(tree, dir)),
].filter(path => path.endsWith('.md')).sort();

function toolWords(layer, tree) {
  if (!layer.toolWords?.length) return [];
  // A skill's name counts as a slash command, not inside a path.
  const commands = layer.skills.map(name => `(?<![\\w./~>-])/${name}(?![\\w/-])`);
  const word = new RegExp([...commands, `(?<![\\w-])(?:${layer.toolWords.join('|')})(?![a-z0-9-]|_(?!_))`].join('|'), 'i');
  const allowed = Object.keys(layer.toolWordsAllowed ?? {});
  return documents(tree).filter(path => !allowed.some(place => place.endsWith('/') ? path.startsWith(place) : path === place))
    .flatMap(path => readFileSync(join(tree, path), 'utf8').split('\n').flatMap((line, index) => {
      const found = line.match(word);
      return found ? [`tool word ${path}:${index + 1}: ${found[0]} belongs to ${layer.name}, which is retired; say the rule without it`] : [];
    }));
}

function inTree(layers, tree) {
  const { roots } = JSON.parse(readFileSync(join(tree, 'skills/catalog.json'), 'utf8'));
  return layers.flatMap(layer => [...layer.skills.flatMap(name => [
    ...(entry(join(tree, 'skills/golem-powers', name)) ? [`skill skills/golem-powers/${name}: ${layer.name} is retired; remove the folder`] : []),
    ...Object.keys(roots).filter(root => roots[root].includes(name))
      .map(root => `catalog skills/catalog.json roots.${root}: ${layer.name} is retired; remove "${name}"`),
  ]), ...toolWords(layer, tree)]);
}

const [flag, folder, ...rest] = process.argv.slice(2);
if (flag !== undefined && (!['--home', '--tree'].includes(flag) || !folder || rest.length)) {
  console.error('usage: retired-layers.mjs [--home <folder> | --tree <checkout>]');
  process.exit(2);
}
if (folder && !statSync(folder, { throwIfNoEntry: false })?.isDirectory()) {
  console.error(`retired-layers: ${folder} is not a folder`);
  process.exit(2);
}
const { layers } = JSON.parse(readFileSync(new URL('../../standards/retired-layers.json', import.meta.url), 'utf8'));
const left = flag === '--tree' ? inTree(layers, folder) : await onMac(layers, folder ?? homedir(), folder ?? '/');
console.log(left.length ? left.join('\n') : 'retired layers: nothing left');
process.exitCode = left.length ? 1 : 0;
