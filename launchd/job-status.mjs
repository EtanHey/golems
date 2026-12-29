// Read-only check behind `launchd/install.sh --status`: is one job installed as the installer would write it now, and
// does launchd know it?   node launchd/job-status.mjs LABEL RENDERED.plist   (exit 0 ok, 1 not)
// The program and AssociatedBundleIdentifiers are left out of the comparison, because the installer swaps the program
// for the job's named app or wrapper (job-app-program.mjs). That program must exist and be executable instead.
import { accessSync, constants, existsSync, readFileSync, realpathSync, statSync } from 'node:fs';
import { spawnSync } from 'node:child_process';
import { homedir } from 'node:os';
import path from 'node:path';
import { isDeepStrictEqual } from 'node:util';
import { fileURLToPath } from 'node:url';

const unxml = s => s.replace(/&(lt|gt|quot|apos|amp);/g, (_, c) => ({ lt: '<', gt: '>', quot: '"', apos: "'", amp: '&' })[c]);

/** The value of an XML plist made of dict, array, string, integer, true and false (all these jobs use).
 *  The header, the doctype and a comment are each one token without a group, and are left out. Any other text between
 *  the tokens, such as a comment that never ends, is an error. */
export function readPlist(text) {
  const tokens = [...text.matchAll(/<\?[^]*?\?>|<!DOCTYPE[^>]*>|<!--[^]*?-->|<(key|string|integer)>([^<]*)<\/\1>|<(\/?[a-z]+)(?:\s[^>]*)?(\/?)>|(\S)/g)]
    .filter(([, leaf, , tag, , stray]) => leaf || tag || stray);
  if (tokens.some(token => token[5])) throw Error('text outside the plist elements');
  let at = 0;
  const value = () => {
    const [, leaf, content, tag] = tokens[at++] ?? [];
    if (leaf === 'integer') return Number(content);
    if (leaf) return unxml(content);
    if (tag === 'true' || tag === 'false') return tag === 'true';
    if (tag === 'string') return '';
    const list = tag === 'array' ? [] : tag === 'dict' ? {} : undefined;
    if (!list) throw Error(`unexpected plist content: ${tag ?? 'end of file'}`);
    if (tokens[at - 1][4]) return list;
    while (tokens[at]?.[3] !== `/${tag}`) {
      if (tag === 'array') list.push(value());
      else { const key = value(); list[key] = value(); }
    }
    at += 1;
    return list;
  };
  if (tokens[at++]?.[3] !== 'plist') throw Error('not a plist');
  const root = value();
  if (tokens[at++]?.[3] !== '/plist') throw Error('missing closing plist tag');
  if (at !== tokens.length) throw Error('unexpected content after plist');
  return root;
}

export function jobProblem(label, rendered, { home = homedir(), uid = process.getuid(), run = spawnSync } = {}) {
  let installed;
  try { installed = readPlist(readFileSync(path.join(home, 'Library/LaunchAgents', `${label}.plist`), 'utf8')); }
  catch (error) { return error.code === 'ENOENT' ? 'not installed' : `unreadable plist: ${error.message}`; }
  const program = installed.ProgramArguments?.[0];
  const shape = ({ AssociatedBundleIdentifiers, ProgramArguments = [], ...rest }) => ({ ...rest, args: ProgramArguments.slice(1) });
  if (!isDeepStrictEqual(shape(installed), shape(readPlist(readFileSync(rendered, 'utf8'))))) return 'drift: the installed plist is not what this checkout installs';
  try {
    if (!statSync(program).isFile()) return `its program is not a file: ${program}`;
    accessSync(program, constants.X_OK);
  } catch { return `its program is missing: ${program}`; }
  // A script the job would start must exist too: a release that does not carry it yet fails every run.
  const script = installed.ProgramArguments.slice(1).find(argument => path.isAbsolute(argument));
  try {
    if (script) {
      if (!statSync(script).isFile()) return `its script is not a file: ${script}`;
      accessSync(script);
    }
  } catch { return `its script is missing: ${script}`; }
  return run('launchctl', ['print', `gui/${uid}/${label}`], { stdio: 'ignore' }).status === 0 ? undefined : 'not loaded';
}

/** When the job last wrote to its log, and the exit status launchd kept. `launchctl list` prints no environment. */
export function lastRun(label, { home = homedir(), run = spawnSync } = {}) {
  let when = 'no log yet';
  try {
    const log = readPlist(readFileSync(path.join(home, 'Library/LaunchAgents', `${label}.plist`), 'utf8')).StandardOutPath;
    when = `last log ${statSync(log).mtime.toISOString().slice(0, 16)}Z`;
  } catch { /* not installed, or it has not run */ }
  const row = (run('launchctl', ['list'], { encoding: 'utf8' }).stdout ?? '').split('\n').map(line => line.split('\t')).find(cells => cells[2] === label);
  return `${when}, ${row ? `last exit ${row[1]}` : 'no exit status'}`;
}

// Node resolves directory links for the module URL, but not for argv[1].
if (process.argv[1] && existsSync(process.argv[1]) && realpathSync(process.argv[1]) === realpathSync(fileURLToPath(import.meta.url))) {
  const [label, rendered] = process.argv.slice(2);
  const problem = jobProblem(label, rendered);
  console.log(`${label}: ${problem ?? 'ok'}${problem === 'not installed' ? '' : ` (${lastRun(label)})`}`);
  process.exitCode = problem ? 1 : 0;
}
