#!/usr/bin/env node
// Added-line publication guard. Optional GitHub evidence can exempt parent history.
import { readFileSync, mkdtempSync, rmSync } from 'node:fs';
import { spawnSync } from 'node:child_process';
import { fileURLToPath } from 'node:url';
import { dirname, join } from 'node:path';
import { tmpdir } from 'node:os';
const source = join(dirname(fileURLToPath(import.meta.url)), '..');
// A path below a device cannot exist, including in a repository controlled by
// the push author. Ignore both local info/grafts and inherited graft overrides.
const noGrafts = '/dev/null/boundary-no-grafts';
// Read ancestry from commit objects, never an on-disk commit-graph cache.
const gitFlags = ['--no-replace-objects', '-c', 'core.commitGraph=false'];
const gitEnv = { ...process.env, GIT_GRAFT_FILE: noGrafts, GIT_NO_REPLACE_OBJECTS: '1' };
const gitInput = (input, ...args) => {
  const r = spawnSync('git', [...gitFlags, ...args], { env: gitEnv, input, encoding: 'utf8', maxBuffer: 128 * 1024 * 1024 });
  if (r.status !== 0) throw new Error('git evidence unavailable');
  return r.stdout;
};
const git = (...args) => gitInput(undefined, ...args);
function parentHistory(pushURL) {
  // Bind metadata to Git's actual push URL, never origin/upstream names or gh's
  // cwd-selected repository. Unknown hosts/transports retain the original scan.
  const match = /^(?:https:\/\/github\.com\/|git@github\.com:|ssh:\/\/git@github\.com\/)([A-Za-z0-9-]+\/[^/?#\s]+?)\/?$/.exec(pushURL ?? '');
  const target = match?.[1].replace(/\.git$/, '');
  const valid = name => typeof name === 'string' && /^[A-Za-z0-9][A-Za-z0-9-]*\/[A-Za-z0-9_.-]+$/.test(name) && !['.', '..'].includes(name.split('/')[1]);
  if (!valid(target)) return {};
  let scratch;
  try {
    const metadata = spawnSync('gh', ['api', '--hostname', 'github.com', 'repos/' + target], {
      encoding: 'utf8', timeout: 10_000, maxBuffer: 1024 * 1024,
    });
    if (metadata.status !== 0) throw new Error('metadata unavailable');
    const repo = JSON.parse(metadata.stdout);
    if (repo.full_name?.toLowerCase() !== target.toLowerCase() || typeof repo.fork !== 'boolean') throw new Error('target mismatch');
    if (!repo.fork) return {};
    const parent = repo.parent?.full_name;
    if (!valid(parent) || parent.toLowerCase() === target.toLowerCase()) throw new Error('invalid parent');
    // No local refs, alternates, grafts, templates, URL rewrites, config includes,
    // or inherited Git environment may supply the publication evidence.
    scratch = mkdtempSync(join(tmpdir(), 'boundary-parent-'));
    const env = Object.fromEntries(Object.entries(process.env).filter(([key]) => !key.startsWith('GIT_')));
    Object.assign(env, { GIT_CONFIG_NOSYSTEM: '1', GIT_CONFIG_GLOBAL: '/dev/null', GIT_TERMINAL_PROMPT: '0', GIT_NO_LAZY_FETCH: '1', GIT_GRAFT_FILE: noGrafts, GIT_NO_REPLACE_OBJECTS: '1' });
    const isolated = (...args) => {
      const r = spawnSync('git', [...gitFlags, '-C', scratch, ...args], {
        env, encoding: 'utf8', timeout: 60_000, maxBuffer: 128 * 1024 * 1024,
      });
      if (r.status !== 0) throw new Error('parent history unavailable');
      return r.stdout;
    };
    isolated('init', '--bare', '--template=');
    isolated('-c', 'protocol.allow=never', '-c', 'protocol.https.allow=always', '-c', 'http.followRedirects=false',
      'fetch', '--no-tags', '--filter=tree:0', 'https://github.com/' + parent + '.git', '+refs/heads/*:refs/heads/*');
    const commits = new Set(isolated('rev-list', '--all').trim().split('\n').filter(Boolean));
    if (!commits.size) throw new Error('empty parent history');
    return { commits };
  } catch {
    console.error('boundary-prepush: parent evidence unavailable; scanning without parent exemptions');
    return {};
  } finally { if (scratch) rmSync(scratch, { recursive: true, force: true }); }
}
let destinationExclusions, destinationEvidenceUnavailable = false;
function advertisedExclusions() {
  if (destinationExclusions) return destinationExclusions;
  destinationExclusions = [];
  // Check Git's second hook argument for another fetch-side URL rewrite before
  // reading its advertisement. Configured transport helpers remain trusted.
  // Local default branches and refs/remotes/* never prove publication there.
  const destination = process.argv[3];
  const resolved = destination && spawnSync('git', [...gitFlags, 'ls-remote', '--get-url', '--', destination], {
    env: gitEnv, encoding: 'utf8', timeout: 15_000, maxBuffer: 1024 * 1024,
  });
  if (!resolved || resolved.status !== 0 || resolved.stdout.trim() !== destination) {
    destinationEvidenceUnavailable = true;
    console.error('boundary-prepush: destination URL rewritten or unavailable; scanning full history');
    return destinationExclusions;
  }
  const advertised = spawnSync('git', [...gitFlags, 'ls-remote', '--refs', '--', destination], {
    encoding: 'utf8', timeout: 15_000, maxBuffer: 128 * 1024 * 1024,
    env: { ...gitEnv, GIT_TERMINAL_PROMPT: '0' },
  });
  const rows = advertised?.stdout?.trim().split('\n').filter(Boolean) ?? [];
  if (!advertised || advertised.status !== 0 || rows.some(row => !/^[a-f0-9]{40,64}\trefs\/\S+$/.test(row))) {
    destinationEvidenceUnavailable = true;
    // Keep child output private. A failed/partial advertisement cannot exclude
    // anything: large repos may rescan thousands of commits and fail on old PII.
    console.error('boundary-prepush: destination advertisement unavailable; scanning full history (historical violations may refuse the push)');
    return destinationExclusions;
  }
  const tips = [...new Set(rows.map(row => row.split('\t')[0]))];
  if (!tips.length) return destinationExclusions;
  // Batch the local check: large destinations can advertise thousands of refs.
  // Disable promisor fetching so an absent tip remains absent, without network.
  const local = spawnSync('git', [...gitFlags, 'cat-file', '--batch-check=%(objectname) %(objecttype)'], {
    input: tips.map(sha => sha + '^{commit}\n').join(''), encoding: 'utf8',
    env: { ...gitEnv, GIT_NO_LAZY_FETCH: '1' }, timeout: 15_000, maxBuffer: 128 * 1024 * 1024,
  });
  if (local.status !== 0) return destinationExclusions;
  const objects = local.stdout.trim().split('\n');
  if (objects.length !== tips.length) return destinationExclusions;
  for (const [index, sha] of tips.entries()) {
    // Unknown remote objects cannot be rev-list boundaries. Never resolve the
    // advertised names via local refs; annotated tags must peel to a commit.
    if (/^[a-f0-9]{40,64} commit$/.test(objects[index])) destinationExclusions.push('^' + sha);
  }
  return destinationExclusions;
}
// The public policy uses quoted scalars and POSIX character classes.
// Reject unknown classes rather than silently weakening their translation.
function regex(value) {
  const classes = { alnum: 'a-zA-Z0-9', alpha: 'a-zA-Z', digit: '0-9', space: '\\s', cntrl: '\\x00-\\x1f\\x7f' };
  const translated = value.replace(/\[:([a-z]+):\]/g, (_, c) => {
    if (!classes[c]) throw new Error('unsupported policy character class');
    return classes[c];
  });
  return new RegExp(translated, 'gi');
}
function policy() {
  let section, klass, kind;
  const rules = new Map();
  for (const line of readFileSync(join(source, 'publish-boundary-policy.yaml'), 'utf8').split('\n')) {
    if (/^[a-z_]+:/.test(line)) section = line.split(':')[0];
    if (section !== 'forbidden_classes' && section !== 'push_patterns') continue;
    const c = /^  ([a-z0-9_-]+):/.exec(line);
    if (c) { klass = c[1]; rules.set(klass, { patterns: [], allowed_patterns: [], allowed_versions: [] }); kind = null; }
    const k = /^    (patterns|allowed_patterns|allowed_versions):/.exec(line);
    if (k) kind = k[1];
    const scalar = /^      - '(.*)'\s*$/.exec(line);
    if (scalar && kind) rules.get(klass)[kind].push(regex(scalar[1].replaceAll("''", "'")));
    else if (/^      -/.test(line)) throw new Error('unsupported policy scalar');
  }
  if (![...rules.values()].some(r => r.patterns.length)) throw new Error('empty policy');
  return rules;
}
function allowlist() {
  const result = new Set();
  for (let line of readFileSync(join(source, '..', '.publish-boundary-allow'), 'utf8').split('\n')) {
    line = line.replace(/\r$/, '');
    if (!line || line.startsWith('#')) continue;
    if (line.startsWith('/') || line.includes('..') || /[*?[]/.test(line) || line.endsWith('/') || result.has(line))
      throw new Error('invalid exact-path allowlist');
    result.add(line);
  }
  return result;
}
try {
  const rules = policy(), allowed = allowlist();
  const input = readFileSync(0, 'utf8').trim();
  if (!input) throw new Error('missing pre-push ref evidence');
  const parent = parentHistory(process.argv[3]);
  const minutes = await import('./actions-minutes-lint.mjs');
  let minutesVisibility;
  let checked = 0;
  const scanned = new Set();
  for (const row of input.split('\n')) {
    const fields = row.split(/\s+/);
    if (fields.length !== 4 || !fields[1].match(/^[a-f0-9]{40,64}$/) || !fields[3].match(/^[a-f0-9]{40,64}$/)) throw new Error('invalid pre-push ref evidence');
    const [, head, , remote] = fields;
    if (/^0+$/.test(head)) continue;
    git('cat-file', '-e', head + '^{commit}');
    // Fresh destination tips exempt already-published history on every ref.
    // Git's old tip remains a boundary even when the advertisement is unavailable.
    // Verified parent evidence additionally exempts the fetched public graph.
    const exclusions = [...advertisedExclusions(), ...(/^0+$/.test(remote) ? [] : ['^' + remote])];
    const commits = gitInput([head, ...exclusions].join('\n') + '\n', 'rev-list', '--stdin').trim().split('\n').filter(Boolean).filter(commit => !parent.commits?.has(commit));
    // Actions executes the pushed tip, so repaired intermediate workflow trees
    // need no history rewrite. Publication scanning below still checks history.
    const workflowChanged = commits.some(commit => git('diff-tree', '--root', '-m', '--no-commit-id', '--name-only', '-r', commit)
      .split('\n').some(file => /^\.github\/workflows\/[^/]+\.ya?ml$/.test(file)));
    if (workflowChanged) minutesVisibility ??= minutes.visibility(minutes.githubRepo(process.argv[3]));
    if (workflowChanged && minutesVisibility !== 'public') {
      const files = git('ls-tree', '-z', head, '--', '.github/workflows/').split('\0').flatMap(row => {
        const blob = /^\d+ blob [a-f0-9]+\t(.+)$/.exec(row);
        return blob && /^\.github\/workflows\/[^/]+\.ya?ml$/.test(blob[1]) ? [blob[1]] : [];
      });
      const errors = await minutes.lintRepo({ target: minutes.githubRepo(process.argv[3]) ?? '', state: minutesVisibility, files,
        read: file => git('show', head + ':' + file) });
      if (errors.length) throw new Error('Actions minutes guards missing' + (minutesVisibility === 'unknown' ? '; restore gh auth/network and retry' : ''));
    }
    // Scan merge lines new against ALL parents. Unpublished parent additions
    // are checked in their originating commits, including transient violations.
    // Neither -m nor an aggregate old-tip diff can distinguish imported public
    // lines from authored changes, so use per-commit combined patches only.
    for (const commit of commits) {
      // Only the fixed combined patch is shared. Workflow checks still run per tip.
      if (scanned.has(commit)) continue;
      const args = ['diff-tree', '--root', '-c', '-p', '--no-ext-diff', '--no-textconv', '--no-renames', '--unified=0', commit];
      let file = null, columns = 1, inHunk = false, resultLine = 0;
      for (const line of git(...args).split('\n')) {
        if (line.startsWith('diff ')) { file = null; inHunk = false; }
        else if (/^@@+ /.test(line)) {
          columns = line.indexOf(' ') - 1;
          resultLine = Number(/ [+]([0-9]+)/.exec(line)[1]) - 1;
          inHunk = true;
        }
        else if (!inHunk && line.startsWith('+++ b/')) file = line.slice(6).replace(/\t$/, '');
        else if (!inHunk && line.startsWith('+++ "')) file = JSON.parse(line.slice(4)).slice(2);
        else if (!inHunk && line.startsWith('+++ ')) file = null;
        else if (inHunk && file) {
          // Combined diffs also count result lines shared with some parents.
          if (/^[+ ]+$/.test(line.slice(0, columns))) resultLine++;
          if (!line.startsWith('+'.repeat(columns)) || allowed.has(file) || file === '.publish-boundary-allow' || file === 'scripts/publish-boundary-policy.yaml') continue;
          for (const [name, rule] of rules) {
            let text = line.slice(columns);
            for (const re of rule.allowed_patterns) text = text.replace(re, '');
            for (const re of rule.allowed_versions) text = text.replace(re, token => {
              // Inspect overlapping runs, including suffixes within an octet.
              // A valid address is never a version exemption. Only invalid-octet
              // runs glued to a letter-bearing identifier may be removed.
              const runs = token.matchAll(/(?=(([0-9]{1,3}\.){3}[0-9]{1,3}))/g);
              for (const run of runs) {
                if (run[1].split('.').every(octet => Number(octet) <= 255)) return token;
                if (!/[A-Za-z][A-Za-z0-9]*-$/.test(token.slice(0, run.index).replace(/[0-9]+$/, ''))) return token;
              }
              return '';
            });
            if (rule.patterns.some(re => { re.lastIndex = 0; return re.test(text); })) {
              let remedy = '';
              if (name === 'publication-operational-data') {
                remedy = '; remove private operational data or, for your own synthetic examples, reword the prose or use a portable fixture path';
              } else if (name === 'push-raw-session') {
                remedy = '; remove the private record or use a synthetic fixture without the session envelope';
              }
              const sensitive = [...rules.values()].some(r => r.patterns.some(re => file.search(re) !== -1));
              const path = sensitive ? '<path withheld>' : JSON.stringify(file).slice(1, -1);
              throw new Error(`publication violation (${name}); content withheld at ${path}:${resultLine}${remedy}`);
            }
          }
        }
      }
      scanned.add(commit);
    }
    checked += commits.length;
  }
  console.error(`boundary-prepush: PASS (${checked} commits)`);
} catch (error) { console.error(`boundary-prepush: REFUSED: ${error.message}${destinationEvidenceUnavailable ? '; retry or check destination access' : ''}`); process.exitCode = 1; }
