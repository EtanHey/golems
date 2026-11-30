// Adopt ONE installed LaunchAgent onto its own signed, named app (build-job-app.mjs),
// so Login Items shows "<Name>" with an icon instead of a bare runtime.
//   node launchd/adopt-job-app.mjs <label> [--dry-run] [--host m4|m1] [--sign IDENTITY]
//   node launchd/adopt-job-app.mjs <label> --rollback [--dry-run] [--host m4|m1]
// Test seams: HOME, JOB_APPS_MANIFEST, JOB_APPS_LAUNCHCTL, JOB_APPS_LSREGISTER;
// --adhoc-for-test is refused unless HOME is synthetic.
import { chmodSync, closeSync, constants, existsSync, fchmodSync, fsyncSync, lstatSync, mkdirSync, openSync, readFileSync, readdirSync, renameSync, unlinkSync, writeFileSync } from 'node:fs';
import { spawnSync } from 'node:child_process';
import { randomBytes } from 'node:crypto';
import os from 'node:os';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import { buildJobApp } from './build-job-app.mjs';

const here = path.dirname(fileURLToPath(import.meta.url));
const repoRoot = path.resolve(here, '..');
const LSREGISTER = '/System/Library/Frameworks/CoreServices.framework/Frameworks/LaunchServices.framework/Support/lsregister';
const PRIVACY = ['none-found', 'not-scanned', 'needs-loader'];
const LABEL = /^[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)+$/;

function command(program, args, options = {}) {
  const result = spawnSync(program, args, { encoding: 'utf8', ...options });
  if (result.error || result.status !== 0) throw Error(`${path.basename(program)} ${args[0] ?? ''}: ${(result.error?.message ?? result.stderr ?? '').trim() || `exit ${result.status}`}`);
  return result.stdout;
}
const sleep = ms => Atomics.wait(new Int32Array(new SharedArrayBuffer(4)), 0, 0, ms);
const tilde = (value, home) => value.startsWith('~/') ? path.join(home, value.slice(2)) : value;
const stamp = () => new Date().toISOString().replace(/[-:]/g, '').replace('.', '');

/** Validate the checked-in manifest; returns it unchanged. */
export function validateManifest(manifest) {
  const fail = message => { throw Error(`job-apps manifest: ${message}`); };
  if (manifest?.schema !== 1 || !Array.isArray(manifest.jobs)) fail('schema 1 with a jobs array required');
  for (const key of ['appsDir', 'backupsDir']) if (!manifest[key]?.startsWith('~/')) fail(`${key} must be ~-relative`);
  const hosts = Object.keys(manifest.hosts ?? {});
  const seen = new Set();
  for (const job of manifest.jobs) {
    if (!LABEL.test(job.label ?? '') || seen.has(job.label)) fail(`bad or duplicate label: ${job.label}`);
    seen.add(job.label);
    if (!job.name?.trim() || /[/:\x00-\x1f]/.test(job.name)) fail(`bad name for ${job.label}`);
    if (!job.owner) fail(`owner missing for ${job.label}`);
    if (job.icon !== 'default' && !manifest.icons?.[job.icon]) fail(`unknown icon ${job.icon} for ${job.label}`);
    if (!Array.isArray(job.hosts) || !job.hosts.length || job.hosts.some(h => !hosts.includes(h))) fail(`bad hosts for ${job.label}`);
    if (!Array.isArray(job.adopted) || job.adopted.some(h => !job.hosts.includes(h))) fail(`adopted must be a subset of hosts for ${job.label}`);
    if (typeof job.interpreter !== 'boolean' || !PRIVACY.includes(job.privacy)) fail(`interpreter/privacy missing for ${job.label}`);
  }
  if (new Set(manifest.jobs.map(j => j.name)).size !== manifest.jobs.length) fail('names must be unique (one app per job)');
  return manifest;
}

export function loadManifest(file = process.env.JOB_APPS_MANIFEST || path.join(here, 'job-apps.json')) {
  return validateManifest(JSON.parse(readFileSync(file, 'utf8')));
}

function parse(argv) {
  const options = { label: argv[0] };
  if (!LABEL.test(options.label ?? '')) throw Error('usage: adopt-job-app.mjs <label> [--dry-run] [--rollback] [--host NAME] [--sign IDENTITY]');
  for (let i = 1; i < argv.length; i++) {
    const key = argv[i];
    if (['--dry-run', '--rollback', '--adhoc-for-test'].includes(key)) { options[key.slice(2)] = true; continue; }
    if (!['--host', '--sign'].includes(key) || !argv[i + 1] || argv[i + 1].startsWith('--')) throw Error(`invalid option or missing value: ${key}`);
    options[key.slice(2)] = argv[++i];
  }
  if (options['adhoc-for-test'] && options.sign) throw Error('use either --sign or --adhoc-for-test');
  return options;
}

function context(options, env = process.env) {
  const home = env.HOME;
  if (!home || !path.isAbsolute(home) || path.resolve(home) !== home) throw Error('canonical absolute HOME required');
  if (options['adhoc-for-test'] && home === os.userInfo().homedir) throw Error('--adhoc-for-test needs a synthetic HOME; installed jobs use the Developer ID identity');
  const manifest = loadManifest(env.JOB_APPS_MANIFEST || undefined);
  const job = manifest.jobs.find(j => j.label === options.label);
  if (!job) throw Error(`${options.label} is not in the job-apps manifest`);
  let host = options.host;
  if (!host) {
    const local = command('/usr/sbin/scutil', ['--get', 'LocalHostName']).trim();
    host = Object.entries(manifest.hosts).find(([, h]) => h.localHostName === local)?.[0];
    if (!host) throw Error(`unknown host ${local}; pass --host`);
  }
  if (!job.hosts.includes(host)) throw Error(`${job.label} is not listed for host ${host}`);
  const appsDir = tilde(manifest.appsDir, home);
  const app = path.join(appsDir, `${job.name}.app`);
  return {
    home, host, job, manifest, appsDir, app,
    launcher: path.join(app, 'Contents/MacOS/JobLauncher'),
    id: `${job.label}.app`,
    plist: path.join(home, 'Library/LaunchAgents', `${job.label}.plist`),
    backupsDir: tilde(manifest.backupsDir, home),
    launchctl: env.JOB_APPS_LAUNCHCTL || '/bin/launchctl',
    lsregister: env.JOB_APPS_LSREGISTER || LSREGISTER,
    domain: `gui/${process.getuid()}`,
  };
}

function readJob(file) {
  const info = lstatSync(file);
  if (!info.isFile()) throw Error(`refusing non-regular plist: ${file}`);
  const xml = command('/usr/bin/plutil', ['-convert', 'xml1', '-o', '-', '--', file]);
  const get = (key, format = 'json') => {
    const r = spawnSync('/usr/bin/plutil', ['-extract', key, format, '-o', '-', '--', '-'], { input: xml, encoding: 'utf8' });
    if (r.status !== 0) return undefined;
    return format === 'json' ? JSON.parse(r.stdout) : format === 'raw' ? r.stdout.replace(/\n$/, '') : r.stdout;
  };
  const args = get('ProgramArguments');
  if (!Array.isArray(args) || !args.length || args.some(a => typeof a !== 'string')) throw Error(`${file}: ProgramArguments must be a non-empty string array`);
  for (const key of ['Program', 'BundleProgram']) if (get(key, 'xml1') !== undefined) throw Error(`${file}: ${key} overrides ProgramArguments`);
  return { label: get('Label', 'raw'), args, associations: get('AssociatedBundleIdentifiers') ?? [] };
}

function appInfo(c) {
  if (!existsSync(c.app)) return undefined;
  const verified = spawnSync('/usr/bin/codesign', ['--verify', '--strict', c.app]).status === 0;
  const info = JSON.parse(command('/usr/bin/plutil', ['-convert', 'json', '-o', '-', '--', path.join(c.app, 'Contents/Info.plist')]));
  return { verified, id: info.CFBundleIdentifier, name: info.CFBundleName, program: info.JobLauncherProgram };
}

/** Decide what adoption would do. Pure reads; refuses anything it cannot reconcile. */
export function planAdoption(c) {
  const current = readJob(c.plist);
  if (current.label !== c.job.label) throw Error(`${c.plist}: Label is ${current.label}`);
  const app = appInfo(c);
  const matches = program => app && app.verified && app.id === c.id && app.name === c.job.name && app.program === program;
  const argv0 = current.args[0];
  if (argv0 === c.launcher) {
    if (app && matches(app.program) && current.associations.includes(c.id)) return { state: 'already-adopted', current, program: app.program };
    throw Error(`${c.job.label} is already adopted with different bytes (app unsigned, mismatched or association missing); run --rollback and reconcile by hand`);
  }
  if (argv0.startsWith(c.appsDir + path.sep)) throw Error(`${c.job.label} already points at another job app: ${argv0}`);
  if (app && !matches(argv0)) throw Error(`existing ${c.app} differs (signature, identifier, name or program); refusing to reuse or replace it`);
  return { state: app ? 'reuse-app' : 'build', current, program: argv0 };
}

function loaded(c) {
  const out = command(c.launchctl, ['list']);
  return out.split('\n').some(line => line.split('\t')[2] === c.job.label);
}
function bootout(c) {
  spawnSync(c.launchctl, ['bootout', `${c.domain}/${c.job.label}`], { stdio: 'ignore' });
  // bootout can return before launchd finishes removing the service.
  for (let attempt = 0; attempt < 25; attempt++) { if (!loaded(c)) return; sleep(200); }
  throw Error(`${c.job.label} still loaded after bootout`);
}
const bootstrap = c => spawnSync(c.launchctl, ['bootstrap', c.domain, c.plist], { encoding: 'utf8' }).status === 0;

/**
 * Write `bytes` to a new private file (0600 from creation, no copied ACL), then set `mode`.
 * Plists can carry EnvironmentVariables: never widen them, even briefly.
 */
function writePrivate(file, bytes, mode = 0o600) {
  const fd = openSync(file, constants.O_WRONLY | constants.O_CREAT | constants.O_EXCL | constants.O_NOFOLLOW, 0o600);
  try { writeFileSync(fd, bytes); fchmodSync(fd, mode); fsyncSync(fd); }
  catch (error) { closeSync(fd); unlinkSync(file); throw error; }
  closeSync(fd);
}
/** Atomically put `source`'s bytes at the plist path with `mode` (write beside, then rename). */
function placePlist(c, source, mode) {
  const staged = `${c.plist}.staged-${randomBytes(4).toString('hex')}`;
  writePrivate(staged, readFileSync(source), mode);
  try { renameSync(staged, c.plist); }
  catch (error) { unlinkSync(staged); throw error; }
}
function privateBackupsDir(c) {
  mkdirSync(c.backupsDir, { recursive: true, mode: 0o700 });
  chmodSync(c.backupsDir, 0o700);
}
function saveCopy(c, kind) {
  privateBackupsDir(c);
  const file = path.join(c.backupsDir, `${c.job.label}.${stamp()}.${randomBytes(3).toString('hex')}.${kind}.plist`);
  writePrivate(file, readFileSync(c.plist));
  if (!readFileSync(file).equals(readFileSync(c.plist))) throw Error(`backup differs from ${c.plist}`);
  return file;
}

/**
 * Swap the plist to `next`; reload only if the job was loaded. Every failure after bootout
 * (write, rename, bootstrap, the follow-up listing) restores `restore` and reloads it.
 */
function swapAndReload(c, next, restore, log) {
  const mode = lstatSync(c.plist).mode & 0o777;
  const wasLoaded = loaded(c);
  if (wasLoaded) bootout(c); // A throw here changed nothing: the old job is still loaded.
  try {
    placePlist(c, next, mode);
    if (!wasLoaded) { log(`${c.job.label} was not loaded; plist replaced, left unloaded`); return; }
    if (!bootstrap(c)) throw Error(`bootstrap failed for ${c.job.label}`);
    if (!loaded(c)) throw Error(`${c.job.label} bootstrapped but is not listed`);
  } catch (primary) {
    log(`ERROR: ${primary.message}; restoring ${restore}`);
    try {
      if (wasLoaded && loaded(c)) bootout(c);
      let same = false;
      try { same = readFileSync(c.plist).equals(readFileSync(restore)); } catch { /* unreadable: place it */ }
      if (!same) placePlist(c, restore, mode);
      if (wasLoaded) {
        if (!bootstrap(c)) throw Error('the restored plist did not bootstrap');
        if (!loaded(c)) throw Error('the restored job is not listed');
      }
    } catch (recovery) {
      throw Error(`${primary.message}; recovery also failed: ${recovery.message}; backup kept at ${restore}`);
    }
    throw Error(`${primary.message}; previous definition restored${wasLoaded ? ' and reloaded' : ''} (backup kept at ${restore})`);
  }
}

function iconFile(c) {
  if (c.job.icon === 'default') return undefined;
  const source = c.manifest.icons[c.job.icon];
  if (source.app) {
    let name = command('/usr/bin/plutil', ['-extract', 'CFBundleIconFile', 'raw', '-o', '-', '--', path.join(source.app, 'Contents/Info.plist')]).trim();
    if (!path.extname(name)) name += '.icns';
    const file = path.join(source.app, 'Contents/Resources', name);
    if (!existsSync(file)) throw Error(`icon ${file} missing`);
    return file;
  }
  const file = path.resolve(repoRoot, source.repo);
  if (!/\.(png|icns)$/i.test(file)) throw Error(`icon ${source.repo} needs a PNG or ICNS rendering first`);
  return file;
}

function builderArgs(c, program) {
  return ['--label', c.job.label, '--name', c.job.name, '--program', program, '--out', c.appsDir, ...(c.job.interpreter ? ['--allow-interpreter'] : [])];
}

export function adopt(c, options, log = console.log) {
  const plan = planAdoption(c);
  const icon = plan.state === 'build' ? iconFile(c) : undefined;
  const identity = options.sign ?? c.manifest.signingIdentity;
  log(`label: ${c.job.label}  host: ${c.host}  state: ${plan.state}`);
  log(`program (kept as the app's fixed target): ${plan.program}`);
  log(`app: ${c.app}  bundle id: ${c.id}  icon: ${icon ?? 'builder default'}`);
  if (plan.state === 'already-adopted') { log('already adopted; nothing to do'); return plan; }
  log(`ProgramArguments[0]: ${plan.current.args[0]} -> ${c.launcher}`);
  log(`AssociatedBundleIdentifiers: ${JSON.stringify(plan.current.associations)} -> ${JSON.stringify([...new Set([...plan.current.associations, c.id])])}`);
  if (options['dry-run']) {
    log(`dry run: would ${plan.state === 'build' ? `build and sign (${options['adhoc-for-test'] ? 'ad-hoc' : identity}), ` : ''}register with Launch Services, back up the plist under ${c.backupsDir}, write the patch and reload`);
    return plan;
  }
  if (plan.state === 'build') {
    mkdirSync(c.appsDir, { recursive: true });
    const sign = options['adhoc-for-test'] ? ['--adhoc-for-test'] : ['--sign', identity];
    log(buildJobApp([...builderArgs(c, plan.program), ...(icon ? ['--icon', icon] : []), ...sign]).trim());
  }
  command(c.lsregister, ['-f', c.app]);
  const patched = buildJobApp([...builderArgs(c, plan.program), '--plist-patch', c.plist]);
  const backup = saveCopy(c, 'backup');
  log(`backup: ${backup}`);
  const candidate = path.join(c.backupsDir, `${c.job.label}.${stamp()}.${randomBytes(3).toString('hex')}.candidate.plist`);
  writePrivate(candidate, patched);
  try {
    command('/usr/bin/plutil', ['-lint', candidate]);
    swapAndReload(c, candidate, backup, log);
  } finally { unlinkSync(candidate); }
  log(`adopted ${c.job.label}`);
  return plan;
}

/** Restore the newest backup; the replaced plist is kept beside it, never deleted. */
export function rollback(c, options, log = console.log) {
  const prefix = `${c.job.label}.`;
  const backups = existsSync(c.backupsDir) ? readdirSync(c.backupsDir).filter(f => f.startsWith(prefix) && f.endsWith('.backup.plist')).sort() : [];
  if (!backups.length) throw Error(`no backup for ${c.job.label} in ${c.backupsDir}`);
  const newest = path.join(c.backupsDir, backups.at(-1));
  if (readJob(newest).label !== c.job.label) throw Error(`${newest} is not a ${c.job.label} plist`);
  command('/usr/bin/plutil', ['-lint', newest]);
  // Same guard as adoption: a regular plist for this label, no Program/BundleProgram override.
  if (readJob(c.plist).label !== c.job.label) throw Error(`${c.plist}: Label is not ${c.job.label}`);
  log(`rollback ${c.job.label}: restore ${newest}`);
  if (options['dry-run']) { log('dry run: would save the current plist, restore that backup and reload'); return newest; }
  const replaced = saveCopy(c, 'replaced');
  log(`current plist kept at ${replaced}; app left installed at ${c.app}`);
  swapAndReload(c, newest, replaced, log);
  log(`rolled back ${c.job.label}`);
  return newest;
}

if (process.argv[1] && path.resolve(process.argv[1]) === fileURLToPath(import.meta.url)) {
  try {
    if (process.platform !== 'darwin') throw Error('macOS required');
    const options = parse(process.argv.slice(2));
    const c = context(options);
    (options.rollback ? rollback : adopt)(c, options);
  } catch (error) { console.error(`adopt-job-app: ${error.message}`); process.exitCode = 1; }
}
