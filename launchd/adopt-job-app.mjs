// Adopt ONE installed LaunchAgent onto its own signed, named app (build-job-app.mjs),
// so Login Items shows "<Name>" with an icon instead of a bare runtime.
//   node launchd/adopt-job-app.mjs <label> [--dry-run] [--host m4|m1] [--sign IDENTITY]
//   node launchd/adopt-job-app.mjs <label> --rollback [--dry-run] [--host m4|m1]
//   node launchd/adopt-job-app.mjs <label> --relocate [--dry-run] [--host m4|m1]   (move onto appsDir/name/icon)
//   node launchd/adopt-job-app.mjs <label> --reprogram /absolute/program [--dry-run] [--host m4|m1]   (change the program the app starts)
//   node launchd/adopt-job-app.mjs <label> --retire '<Name>.app' [--dry-run] [--host m4|m1]
// Test seams: HOME, JOB_APPS_MANIFEST, JOB_APPS_LAUNCHCTL, JOB_APPS_LSREGISTER;
// --adhoc-for-test is refused unless HOME is synthetic.
import { accessSync, chmodSync, closeSync, constants, existsSync, fchmodSync, fsyncSync, lstatSync, mkdirSync, openSync, readFileSync, readdirSync, realpathSync, renameSync, rmdirSync, unlinkSync, writeFileSync } from 'node:fs';
import { spawnSync } from 'node:child_process';
import { randomBytes } from 'node:crypto';
import os from 'node:os';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import { buildJobApp, checkLocalInterpreter } from './build-job-app.mjs';
import { claimInstall } from './install-lock.mjs';

const here = path.dirname(fileURLToPath(import.meta.url));
const repoRoot = path.resolve(here, '..');
const LSREGISTER = '/System/Library/Frameworks/CoreServices.framework/Frameworks/LaunchServices.framework/Support/lsregister';
const PRIVACY = ['none-found', 'not-scanned', 'needs-loader'];
const LABEL = /^[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)+$/;
const APP_BASENAME = /^[^/\\:\x00-\x1f]+\.app$/;
export const NAME_PREFIX = 14;
/**
 * The apps folder must not be (inside) an Applications folder, which the Apps view lists, and must sit in a `.noindex`
 * folder, which Spotlight skips. Case-insensitive, like the default APFS volume. `home` is `~` for the manifest form.
 */
export function assertAppsDirPolicy(dir, home) {
  const lower = dir.toLowerCase();
  for (const apps of [`${home}/applications`, '/applications']) {
    if (lower === apps.toLowerCase() || lower.startsWith(`${apps.toLowerCase()}/`)) throw Error(`appsDir must not be inside ${apps === '/applications' ? '/Applications' : '~/Applications'} (the Apps view lists it): ${dir}`);
  }
  if (!dir.split('/').some(part => part.toLowerCase().endsWith('.noindex'))) throw Error(`appsDir must sit in a .noindex folder (Spotlight indexes app bundles elsewhere): ${dir}`);
}
/** Canonical form of a path that may not exist yet: realpath of its deepest existing ancestor plus the rest. */
function canonical(target) {
  const rest = [];
  let probe = path.resolve(target);
  while (!existsSync(probe)) { rest.unshift(path.basename(probe)); probe = path.dirname(probe); }
  return path.join(realpathSync(probe), ...rest);
}
/** Refuse a path any component of which (from `home` down) is a symlink. */
function assertNoSymlinks(home, target) {
  let probe = home;
  for (const part of path.relative(home, target).split(path.sep).filter(Boolean)) {
    probe = path.join(probe, part);
    if (lstatOrUndefined(probe)?.isSymbolicLink()) throw Error(`refusing ${target}: ${probe} is a symlink`);
  }
}
function lstatOrUndefined(file) { try { return lstatSync(file); } catch { return undefined; } }
const LAUNCHER_TAIL = '/Contents/MacOS/JobLauncher';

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
  // macOS lists every app under an Applications folder in its Apps view, and Spotlight indexes app bundles
  // elsewhere in the home folder too (tested on macOS 27, Dec 2026); a `.noindex` folder keeps them out of both.
  // Judge the effective path: normalized (no `..` tricks), case-insensitive (APFS default); context() repeats the
  // check on the canonical path once symlinks can be resolved on this host.
  const appsDir = path.posix.normalize(manifest.appsDir).replace(/(.)\/+$/, '$1');
  if (!appsDir.startsWith('~/') || appsDir.split('/').includes('..')) fail('appsDir must stay inside ~ after normalizing');
  try { assertAppsDirPolicy(appsDir, '~'); } catch (error) { fail(error.message); }
  if (manifest.formerAppsDirs !== undefined && (!Array.isArray(manifest.formerAppsDirs) || manifest.formerAppsDirs.some(d => typeof d !== 'string' || !d.startsWith('~/') || d === manifest.appsDir))) fail('formerAppsDirs must be ~-relative and differ from appsDir');
  const hosts = Object.keys(manifest.hosts ?? {});
  const seen = new Set();
  for (const job of manifest.jobs) {
    if (!LABEL.test(job.label ?? '') || seen.has(job.label)) fail(`bad or duplicate label: ${job.label}`);
    seen.add(job.label);
    if (!job.name?.trim() || /[/:\x00-\x1f]/.test(job.name)) fail(`bad name for ${job.label}`);
    if (!job.owner) fail(`owner missing for ${job.label}`);
    // The builder's plain default tile reads as "no icon" in Login Items: every job names a real one.
    if (job.icon === 'default' || !manifest.icons?.[job.icon]) fail(`${job.label} needs a real icon from icons (not "${job.icon}")`);
    if (!Array.isArray(job.hosts) || !job.hosts.length || job.hosts.some(h => !hosts.includes(h))) fail(`bad hosts for ${job.label}`);
    if (!Array.isArray(job.adopted) || job.adopted.some(h => !job.hosts.includes(h))) fail(`adopted must be a subset of hosts for ${job.label}`);
    if (typeof job.interpreter !== 'boolean' || !PRIVACY.includes(job.privacy)) fail(`interpreter/privacy missing for ${job.label}`);
    if (job.deferred !== undefined && (typeof job.deferred !== 'string' || !job.deferred.trim() || job.adopted.length)) fail(`deferred must be a reason, with no adopted hosts, for ${job.label}`);
    // owner_installer: the installer that renders this plist. "golems <path>" means a golems installer emits the
    // app itself (job-app-program.mjs); another repo opts in after wiring its installer with --owner.
    if (job.installer_emits_app !== undefined && (job.installer_emits_app !== true || typeof job.owner_installer !== 'string' || !job.owner_installer.startsWith(`${job.owner} `))) fail(`installer_emits_app must be true with a matching owner_installer for ${job.label}`);
    if (job.owner_installer !== undefined) {
      if (typeof job.owner_installer !== 'string' || !job.owner_installer.trim()) fail(`owner_installer must name the installer for ${job.label}`);
      if (!job.owner_installer.startsWith('golems ') && !job.installer_emits_app && job.deferred === undefined) fail(`${job.label} is installed by ${job.owner_installer}; defer it until that installer emits the launcher`);
    }
  }
  if (new Set(manifest.jobs.map(j => j.name)).size !== manifest.jobs.length) fail('names must be unique (one app per job)');
  // Narrow views truncate after about 14 characters ("Golems Stream…" was two jobs): the start must tell them apart.
  const prefixes = new Map();
  for (const job of manifest.jobs) {
    const prefix = job.name.slice(0, NAME_PREFIX).toLowerCase();
    if (prefixes.has(prefix)) fail(`names must differ in their first ${NAME_PREFIX} characters: "${prefixes.get(prefix)}" and "${job.name}"`);
    prefixes.set(prefix, job.name);
  }
  return manifest;
}

export function loadManifest(file = process.env.JOB_APPS_MANIFEST || path.join(here, 'job-apps.json')) {
  return validateManifest(JSON.parse(readFileSync(file, 'utf8')));
}

function parse(argv) {
  const options = { label: argv[0] };
  if (!LABEL.test(options.label ?? '')) throw Error('usage: adopt-job-app.mjs <label> [--dry-run] [--rollback|--relocate|--reprogram PATH|--retire NAME.app] [--host NAME] [--sign IDENTITY]');
  for (let i = 1; i < argv.length; i++) {
    const key = argv[i];
    if (['--dry-run', '--rollback', '--relocate', '--adhoc-for-test'].includes(key)) { options[key.slice(2)] = true; continue; }
    if (!['--host', '--sign', '--retire', '--reprogram'].includes(key) || !argv[i + 1] || argv[i + 1].startsWith('--')) throw Error(`invalid option or missing value: ${key}`);
    options[key.slice(2)] = argv[++i];
  }
  if (options['adhoc-for-test'] && options.sign) throw Error('use either --sign or --adhoc-for-test');
  if ([options.rollback, options.relocate, options.retire, options.reprogram].filter(Boolean).length > 1) throw Error('choose one of --rollback, --relocate, --reprogram or --retire');
  if (options.retire && (options.sign || options['adhoc-for-test'])) throw Error('--retire does not sign apps');
  return options;
}

export function context(options, env = process.env) {
  const home = env.HOME;
  if (!home || !path.isAbsolute(home) || path.resolve(home) !== home) throw Error('canonical absolute HOME required');
  if (options['adhoc-for-test'] && home === os.userInfo().homedir) throw Error('--adhoc-for-test needs a synthetic HOME; installed jobs use the Developer ID identity');
  const manifest = loadManifest(env.JOB_APPS_MANIFEST || undefined);
  const activeJob = manifest.jobs.find(j => j.label === options.label);
  if (options.retire) {
    if (activeJob) throw Error(`${options.label} is still in the job-apps manifest; refusing to retire it`);
    if (!APP_BASENAME.test(options.retire)) throw Error('--retire requires an app basename ending in .app');
  } else if (!activeJob) throw Error(`${options.label} is not in the job-apps manifest`);
  const job = activeJob ?? { label: options.label, hosts: Object.keys(manifest.hosts) };
  // A deferred job must not be reloaded; rollback stays available.
  if (job.deferred && !options.rollback) throw Error(`${job.label} is deferred: ${job.deferred}`);
  // A hand-patched plist would be reverted by the next install; the installer adopts it instead.
  // --relocate only moves an adopted job to the manifest's appsDir, name and icon: the same bytes the installer emits.
  if (job.owner_installer && !options.rollback && !options.installer && !(options.relocate && job.owner_installer.startsWith('golems '))) {
    throw Error(`${job.label} is installed by ${job.owner_installer.replace(/^golems /, '')}; reinstall it through that installer, which emits the app itself`);
  }
  let host = options.host;
  if (!host) {
    const local = command('/usr/sbin/scutil', ['--get', 'LocalHostName']).trim();
    host = Object.entries(manifest.hosts).find(([, h]) => h.localHostName === local)?.[0];
    if (!host) throw Error(`unknown host ${local}; pass --host`);
  }
  if (!job.hosts.includes(host)) throw Error(`${job.label} is not listed for host ${host}`);
  const appsDir = path.normalize(tilde(manifest.appsDir, home)).replace(/(.)\/+$/, '$1');
  // The manifest form passed validation; the effective folder on this host must too (a symlinked Jobs.noindex
  // pointing into ~/Applications, say).
  assertAppsDirPolicy(canonical(appsDir), realpathSync(home));
  const app = activeJob && path.join(appsDir, `${job.name}.app`);
  return {
    home, host, job, manifest, appsDir, app,
    formerAppsDirs: (manifest.formerAppsDirs ?? []).map(d => tilde(d, home)),
    retiredDir: path.join(appsDir, 'retired'),
    launcher: app && path.join(app, 'Contents/MacOS/JobLauncher'),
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
  // One read: the bytes returned are the bytes judged here, so a caller can hold later checks to exactly these.
  const bytes = readFileSync(file);
  let xml;
  try { xml = command('/usr/bin/plutil', ['-convert', 'xml1', '-o', '-', '--', '-'], { input: bytes }); }
  catch (error) { throw Error(error.message.replace('<stdin>', () => file)); }
  const get = (key, format = 'json') => {
    const r = spawnSync('/usr/bin/plutil', ['-extract', key, format, '-o', '-', '--', '-'], { input: xml, encoding: 'utf8' });
    if (r.status !== 0) return undefined;
    return format === 'json' ? JSON.parse(r.stdout) : format === 'raw' ? r.stdout.replace(/\n$/, '') : r.stdout;
  };
  const args = get('ProgramArguments');
  if (!Array.isArray(args) || !args.length || args.some(a => typeof a !== 'string')) throw Error(`${file}: ProgramArguments must be a non-empty string array`);
  for (const key of ['Program', 'BundleProgram']) if (get(key, 'xml1') !== undefined) throw Error(`${file}: ${key} overrides ProgramArguments`);
  return { label: get('Label', 'raw'), args, associations: get('AssociatedBundleIdentifiers') ?? [], bytes };
}

function appInfo(c) { return readAppInfo(c.app); }
function readAppInfo(app) {
  if (!existsSync(app)) return undefined;
  const verified = spawnSync('/usr/bin/codesign', ['--verify', '--strict', app]).status === 0;
  const info = JSON.parse(command('/usr/bin/plutil', ['-convert', 'json', '-o', '-', '--', path.join(app, 'Contents/Info.plist')]));
  return { verified, id: info.CFBundleIdentifier, name: info.CFBundleName, program: info.JobLauncherProgram, targetHost: info.JobLauncherTargetHost };
}

/**
 * A --for-host app (built on another Mac) records the host it was built for in its sealed Info.plist; it is never
 * reused, registered or restored on any other host. Apps built for their own host record nothing.
 */
const hostFits = (info, host) => info?.targetHost === undefined || info.targetHost === host;
function assertHostFits(c, app, info = readAppInfo(app)) {
  if (!hostFits(info, c.host)) throw Error(`${app} was built for host ${info.targetHost}, not ${c.host}; refusing to use it`);
}

/** An executable regular file on this Mac (a symlink that resolves to one counts). */
function isExecutableFile(program) {
  try { accessSync(program, constants.X_OK); return lstatSync(realpathSync(program)).isFile(); } catch { return false; }
}

/** Decide what adoption would do. Pure reads; refuses anything it cannot reconcile. */
export function planAdoption(c) {
  const current = readJob(c.plist);
  if (current.label !== c.job.label) throw Error(`${c.plist}: Label is ${current.label}`);
  const app = appInfo(c);
  const matches = program => app && app.verified && app.id === c.id && app.name === c.job.name && app.program === program && hostFits(app, c.host);
  const argv0 = current.args[0];
  if (argv0 === c.launcher) {
    if (app && matches(app.program) && current.associations.includes(c.id)) return { state: 'already-adopted', current, program: app.program };
    throw Error(`${c.job.label} is already adopted with different bytes (app unsigned, mismatched or association missing); run --rollback and reconcile by hand`);
  }
  if (argv0.startsWith(c.appsDir + path.sep)) throw Error(`${c.job.label} already points at another job app: ${argv0}`);
  if (c.formerAppsDirs?.some(dir => argv0.startsWith(dir + path.sep))) throw Error(`${c.job.label} runs a job app in a former apps folder (${argv0}); use --relocate`);
  if (app && !matches(argv0)) throw Error(`existing ${c.app} differs (signature, identifier, name, program or target host); refusing to reuse or replace it`);
  // A copied app's target was never checked on this Mac: refuse before any registration or plist change, dry run included.
  if (!isExecutableFile(argv0)) throw Error(`${c.job.label}: program ${argv0} is not an existing executable file on this host; refusing`);
  return { state: app ? 'reuse-app' : 'build', current, program: argv0 };
}

function loaded(c) {
  const out = command(c.launchctl, ['list']);
  return out.split('\n').some(line => line.split('\t')[2] === c.job.label);
}
function bootout(c) {
  spawnSync(c.launchctl, ['bootout', `${c.domain}/${c.job.label}`], { stdio: 'ignore' });
  waitGone(c);
}
/** Wait for launchd to drop the label. A failed listing propagates: the state is then UNKNOWN. */
function waitGone(c) {
  // bootout can return before launchd finishes removing the service.
  for (let attempt = 0; attempt < 25; attempt++) { if (!loaded(c)) return; sleep(200); }
  throw Object.assign(Error(`${c.job.label} still loaded after bootout`), { stillLoaded: true });
}
/** What launchctl confirms about the job right now; a failed listing is said, not guessed. */
function serviceState(c) {
  try { return loaded(c) ? 'is loaded' : 'is not loaded (stopped)'; }
  catch { return 'is in an unknown state (launchctl could not list it)'; }
}
const bootstrap = c =>spawnSync(c.launchctl, ['bootstrap', c.domain, c.plist], { encoding: 'utf8' }).status === 0;
const conflict = message => Object.assign(Error(`conflict: ${message}`), { conflict: true });

/** Remove every ACL entry (inherited ones included) and prove none remains. */
function stripAcl(file) {
  command('/bin/chmod', ['-N', file]);
  if (command('/bin/ls', ['-led', file]).split('\n').slice(1).some(line => /^\s*\d+:/.test(line))) throw Error(`an ACL remains on ${file}`);
}
/**
 * Write `bytes` to a new file that is private before any byte lands: created 0600, its
 * inherited ACL stripped and verified gone, then given `mode`. Plists can carry
 * EnvironmentVariables, so they are never widened, even briefly.
 */
function writePrivate(file, bytes, mode = 0o600) {
  const fd = openSync(file, constants.O_WRONLY | constants.O_CREAT | constants.O_EXCL | constants.O_NOFOLLOW, 0o600);
  try { stripAcl(file); writeFileSync(fd, bytes); fchmodSync(fd, mode); fsyncSync(fd); }
  catch (error) { closeSync(fd); unlinkSync(file); throw error; }
  closeSync(fd);
}
/**
 * Put `bytes` at the plist path with `mode` (write beside, then rename), only while the
 * installed file still holds `expected`; otherwise leave the newer file and refuse.
 */
function placePlist(c, bytes, mode, expected) {
  const staged = `${c.plist}.staged-${randomBytes(4).toString('hex')}`;
  writePrivate(staged, bytes, mode);
  try {
    if (!readFileSync(c.plist).equals(expected)) throw conflict(`${c.plist} changed during this run; the newer file was left in place`);
    renameSync(staged, c.plist);
  } catch (error) { unlinkSync(staged); throw error; }
}
function privateBackupsDir(c) {
  mkdirSync(c.backupsDir, { recursive: true, mode: 0o700 });
  chmodSync(c.backupsDir, 0o700);
  stripAcl(c.backupsDir);
}
function saveCopy(c, kind, expected) {
  privateBackupsDir(c);
  const file = path.join(c.backupsDir, `${c.job.label}.${stamp()}.${randomBytes(3).toString('hex')}.${kind}.plist`);
  writePrivate(file, expected);
  if (!readFileSync(c.plist).equals(expected)) throw conflict(`${c.plist} changed before it was backed up; nothing was replaced`);
  return file;
}
/**
 * What --reprogram saves before the exchange: the app archive, then the plist (`expected`, the validated bytes).
 * The archive keeps one name; the plist's name carries the state, so changing the state is one rename:
 *   reprogram.pending  the exchange has not settled; rollback uses it (a crash left it, or the old app is displaced)
 *   reprogram.backup   the exchange succeeded; an ordinary backup
 *   reprogram.failed   the old app is back; kept for a human, never chosen by rollback
 * Archive and plist are written and synced first, the plist as `reprogram.writing`, which rollback never selects; the
 * rename to pending comes last. So a pending plist is always complete, and so is its archive.
 */
function savePending(c, expected) {
  const plist = path.join(c.backupsDir, `${c.job.label}.${stamp()}.${randomBytes(3).toString('hex')}${PENDING}`);
  const writing = settledName(plist, 'writing');
  try {
    archiveApp(c.app, appArchive(plist));
    const fd = openSync(appArchive(plist), 'r');
    try { fsyncSync(fd); } finally { closeSync(fd); }
    writePrivate(writing, expected);
    if (!readFileSync(c.plist).equals(expected)) throw conflict(`${c.plist} changed since it was checked; the newer file was left in place and nothing was replaced`);
    renameSync(writing, plist);
  } catch (error) {
    for (const file of [writing, appArchive(plist)]) if (lstatOrUndefined(file)) unlinkSync(file);
    throw error;
  }
  return plist;
}
const PENDING = '.reprogram.pending.plist';
const settledName = (pending, state) => `${pending.slice(0, -PENDING.length)}.reprogram.${state}.plist`;
/** The archived app saved with a plist copy; the same file whatever state the plist's name is in. */
const appArchive = plistCopy => plistCopy.replace(/(?:\.(?:pending|backup|failed))?\.plist$/, '.app.zip');
/** One cooperating run per label: an O_EXCL lock file in the backups directory. */
function withLock(c, work) {
  privateBackupsDir(c);
  const lock = path.join(c.backupsDir, `${c.job.label}.lock`);
  try { writePrivate(lock, `${process.pid}\n`); }
  catch (error) {
    if (error.code === 'EEXIST') throw Error(`another run holds ${lock}; if no adopt-job-app run is active, remove it by hand`);
    throw error;
  }
  try { return work(); } finally { unlinkSync(lock); }
}

/**
 * Swap the plist from the `restore` bytes to `next`; reload only if the job was loaded.
 * Everything from bootout on is one transaction: on any failure the previous definition is
 * put back (unless the installed file changed under us: then it is left and reported) and
 * reloaded if it was loaded. Recovery steps run independently; every error is kept.
 * With `bundle` (bundleSwap) the job's app is exchanged in the same transaction, and put back on any failure. If it
 * cannot be put back, the job is not started: whatever sits at the app path is not the app that was trusted.
 */
function swapAndReload(c, next, restore, log, bundle) {
  const mode = lstatSync(c.plist).mode & 0o777;
  const previous = readFileSync(restore);
  const nextBytes = readFileSync(next);
  const wasLoaded = loaded(c); // A throw here changed nothing.
  let published = false;
  try {
    if (wasLoaded) bootout(c);
    // The plist goes first: a newer file found here stops the run before the app is touched. With a bundle, equal
    // bytes (a reprogram) are checked, not rewritten.
    if (!bundle || !nextBytes.equals(previous)) { placePlist(c, nextBytes, mode, previous); published = true; }
    else if (!readFileSync(c.plist).equals(previous)) throw conflict(`${c.plist} changed during this run; the newer file was left in place`);
    if (bundle) {
      bundle.publish();
      // Last look before the job starts (or is left as it is): a writer during the exchange must not decide what runs.
      if (!readFileSync(c.plist).equals(nextBytes)) throw Error(`${c.plist} changed while the app was exchanged`);
      bundle.checkProgram();
    }
    if (!wasLoaded) { log(`${c.job.label} was not loaded; ${bundle ? 'app' : 'plist'} replaced, left unloaded`); return; }
    if (!bootstrap(c)) throw Error(`bootstrap failed for ${c.job.label}`);
    if (!loaded(c)) throw Error(`${c.job.label} bootstrapped but is not listed`);
  } catch (primary) {
    if (primary.stillLoaded) throw Error(`${primary.message}; the previous job is still loaded and its plist untouched`);
    log(`ERROR: ${primary.message}; restoring ${restore}`);
    const problems = [];
    const step = (name, fn) => { try { return fn(); } catch (error) { problems.push(`${name}: ${error.message}`); return undefined; } };
    const report = tail => Error([primary.message, ...(problems.length ? [`recovery problems: ${problems.join('; ')}`] : []), tail].join('; '));
    if (primary.conflict) throw report(`previous definition kept at ${restore}${wasLoaded ? `; ${c.job.label} is not loaded` : ''}`);
    if (wasLoaded) {
      // Unknown (undefined) is treated like loaded: unload whatever the failed step may have left.
      const state = step('list', () => loaded(c));
      if (state !== false) {
        spawnSync(c.launchctl, ['bootout', `${c.domain}/${c.job.label}`], { stdio: 'ignore' });
        if (state === true) step('unload', () => waitGone(c));
      }
    }
    if (bundle) step('restore app', () => bundle.restore());
    const stuck = bundle?.displaced()
      ? `the job was not started again: ${c.job.label} ${serviceState(c)}; ${bundle.whereabouts()}; recover with: node '${fileURLToPath(import.meta.url)}' ${c.job.label} --rollback --host ${c.host}` : undefined;
    const installed = step('read', () => readFileSync(c.plist));
    if (installed && !installed.equals(published ? nextBytes : previous)) {
      throw report(`conflict: ${c.plist} changed during this run; the newer file was left in place; previous definition kept at ${restore}${stuck ? `; ${stuck}` : bundle ? `; previous app restored; ${c.job.label} ${serviceState(c)}` : ''}`);
    }
    if (installed && published) step('restore', () => placePlist(c, previous, mode, nextBytes));
    if (stuck) throw report(stuck);
    if (bundle?.unverified()) throw report(`job not restarted; previous definition kept at ${restore}`);
    if (wasLoaded) {
      step('bootstrap', () => { if (!bootstrap(c)) throw Error('the restored plist did not bootstrap'); });
      step('verify', () => { if (!loaded(c)) throw Error('the restored job is not listed'); });
    }
    if (!problems.length) throw report(`previous ${bundle ? 'app and ' : ''}definition restored${wasLoaded ? ' and reloaded' : bundle ? '; the job was not loaded and stays unloaded' : ''} (backup kept at ${restore})`);
    throw report(`backup kept at ${restore}`);
  }
}

function bundleKey(app, throwIfNoEntry = true) {
  const info = lstatSync(app, { bigint: true, throwIfNoEntry });
  return info && `${info.dev}:${info.ino}`;
}

/**
 * Exchange the bundle at `app` for the checked one at `staged` (same volume) by rename, for swapAndReload. The old
 * bundle waits beside `staged` until the job is back, so restoring it is a rename too. The two renames are not one
 * atomic step: a crash between them leaves no app, and --rollback recovers from the archive saved before the swap.
 */
function bundleSwap(c, app, staged, original) {
  const held = path.join(path.dirname(staged), 'previous');
  let holding = false;
  let placed = false;
  let unverified = false;
  return {
    publish() {
      unverified = true;
      if (bundleKey(app, false)) { renameSync(app, held); holding = true; }
      if ((holding ? bundleKey(held) : undefined) !== original) throw Error(`${app} changed during the exchange`);
      unverified = false;
      renameSync(staged, app); placed = true;
      if (!verifiedJobApp(app, c.id, c.host)) throw Error(`${app} does not verify after the swap`);
      command(c.lsregister, ['-f', app]);
    },
    /** The target was checked before the exchange, but it is a path: it may lead somewhere else by now. */
    checkProgram() {
      const why = whyNotStartable(c, readAppInfo(app).program, [app, held]);
      if (why) throw Error(`the program changed while the app was exchanged: ${why}`);
    },
    restore() {
      if (placed) { renameSync(app, staged); placed = false; }
      if (holding) {
        renameSync(held, app); holding = false;
        if (!unverified) command(c.lsregister, ['-f', app]);
      }
    },
    unverified: () => unverified,
    /** After restore(): the app path does not hold what it held before the swap. */
    displaced: () => placed || holding,
    whereabouts: () => holding ? `the previous app is at ${held}` : `there was no previous app; ${app} is the one this run placed`,
  };
}
/** Swap app and plist together, then drop the staging folder, unless a failed restore left the old app in it. */
function swapBundleAndReload(c, { app, staged, next, restore, original }, log) {
  const swap = bundleSwap(c, app, staged, original);
  try { swapAndReload(c, next, restore, log, swap); }
  catch (error) { throw swap.displaced() ? Object.assign(error, { keepStaging: true }) : error; }
}
/** Run `work`, then remove its staging folder. A failed removal is reported, not raised: the job's state is settled. */
function withStaging(dir, log, work) {
  const drop = () => { try { removeTree(dir); } catch (error) { log(`WARNING: could not remove ${dir} (${error.message}); remove it by hand`); } };
  let result;
  try { result = work(); } catch (error) { if (!error.keepStaging) drop(); throw error; }
  drop();
  return result;
}
function archiveApp(app, target) {
  command('/usr/bin/ditto', ['-c', '-k', '--keepParent', app, target]);
  if (!lstatSync(target).size) throw Error(`archive ${target} is empty; ${app} left in place`);
}

export function iconFile(c) {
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

export function builderArgs(c, program) {
  return ['--label', c.job.label, '--name', c.job.name, '--program', program, '--out', c.appsDir, ...(c.job.interpreter ? ['--allow-interpreter'] : [])];
}

/** Build and sign this job's app for `program` in `out`; the builder refuses to replace an existing bundle. */
function buildApp(c, program, icon, options, out = c.appsDir) {
  mkdirSync(out, { recursive: true });
  const sign = options['adhoc-for-test'] ? ['--adhoc-for-test'] : ['--sign', options.sign ?? c.manifest.signingIdentity];
  return buildJobApp([...builderArgs({ ...c, appsDir: out }, program), ...(icon ? ['--icon', icon] : []), ...sign]).trim();
}

export const registerApp = c => command(c.lsregister, ['-f', c.app]);

export function adopt(c, options, log = console.log) {
  return options['dry-run'] ? adoptLocked(c, options, log) : withLock(c, () => adoptLocked(c, options, log));
}
function adoptLocked(c, options, log) {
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
  if (plan.state === 'build') log(buildApp(c, plan.program, icon, options));
  registerApp(c);
  const start = readFileSync(c.plist);
  const patched = buildJobApp([...builderArgs(c, plan.program), '--plist-patch', c.plist]);
  const backup = saveCopy(c, 'backup', start);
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

/**
 * This job's apps outside its manifest location: in a former apps folder, or at appsDir under an older name.
 * Anything symlinked (a folder on the way, or an `.app` entry itself) is refused before anything changes: a symlinked
 * `Alias.app` pointing at the active app would otherwise be archived and its target's contents deleted (Codex r1).
 */
function strayApps(c) {
  const found = [];
  const active = existsSync(c.app) ? realpathSync(c.app) : undefined;
  for (const dir of [...c.formerAppsDirs, c.appsDir]) {
    if (!lstatOrUndefined(dir)) continue;
    assertNoSymlinks(c.home, dir);
    for (const name of readdirSync(dir).filter(n => n.endsWith('.app')).sort()) {
      const app = path.join(dir, name);
      if (app === c.app) continue;
      if (lstatSync(app).isSymbolicLink()) throw Error(`refusing to relocate ${c.job.label}: ${app} is a symlink (remove it by hand first)`);
      if (readAppInfo(app)?.id !== c.id) continue;
      if (realpathSync(app) !== path.join(realpathSync(dir), name) || realpathSync(app) === active) throw Error(`refusing to retire ${app}: it is not a plain bundle in ${dir}`);
      found.push(app);
    }
  }
  return found;
}
/**
 * A complete, signed JobLauncher bundle of this job: a real directory (no symlink) with an executable launcher.
 * With `host`, it must also fit that host (hostFits); retirement passes none, so a wrong-host copy can still be retired.
 */
function verifiedJobApp(app, id, host) {
  const st = lstatOrUndefined(app);
  if (!st?.isDirectory()) return false;
  const launcher = path.join(app, LAUNCHER_TAIL.slice(1));
  try { accessSync(launcher, constants.X_OK); } catch { return false; }
  const info = (() => { try { return readAppInfo(app); } catch { return undefined; } })();
  return Boolean(info?.verified && info.id === id && info.program && (host === undefined || hostFits(info, host)));
}
/** Re-point ProgramArguments[0] only (the bundle id, so the association, is unchanged). */
function repointedPlist(c, launcher, { bytes, args, associations }) {
  let text = command('/usr/bin/plutil', ['-convert', 'xml1', '-o', '-', '--', '-'], { input: bytes });
  // `-replace ProgramArguments.0` inserts into an array instead of replacing: replace the whole array.
  text = command('/usr/bin/plutil', ['-replace', 'ProgramArguments', '-json', JSON.stringify([launcher, ...args.slice(1)]), '-o', '-', '--', '-'], { input: text });
  if (!associations.includes(c.id)) text = command('/usr/bin/plutil', ['-replace', 'AssociatedBundleIdentifiers', '-json', JSON.stringify([...associations, c.id]), '-o', '-', '--', '-'], { input: text });
  return text;
}
/**
 * Unregister an old app, archive it under retiredDir (`ditto` zip, kept for --rollback) and remove the bundle; a former
 * folder left empty is removed. The bundle must go: Login Items keeps a file reference to the app that follows a
 * rename or move, so a retained copy (even renamed to a non-bundle name) kept the job's row on the old copy, shown as
 * "<old name>.<stamp>" with a default or folder icon. With the copy gone the row resolves to the new app (M4, Dec 2026).
 */
const RETIRED = '.zip';
function assertRemovableBundle(c, app) {
  // Only this job's verified JobLauncher bundle, a real directory directly in an approved folder that is not the
  // active app. Removal checks the entries separately below.
  const dir = path.dirname(app);
  if (![...c.formerAppsDirs, c.appsDir].includes(dir)) throw Error(`refusing to remove ${app}: outside the apps folders`);
  assertNoSymlinks(c.home, app);
  if (!verifiedJobApp(app, c.id)) throw Error(`refusing to remove ${app}: not a complete, signed job app ${c.id}`);
  if (realpathSync(app) !== path.join(realpathSync(dir), path.basename(app)) || (c.app && existsSync(c.app) && realpathSync(app) === realpathSync(c.app))) throw Error(`refusing to remove ${app}: it resolves to another bundle`);
}
// Record only the entries we saw, treating symlinks as leaves. Check the whole plan before
// deleting anything, then the path again per operation. Node has no unlinkat: a concurrent
// rename between these last lstat calls and unlink/rmdir can still redirect a pathname.
function planRemoval(root) {
  const entries = [];
  function visit(file, checkParent) {
    const before = lstatSync(file, { bigint: true });
    const directory = before.isDirectory();
    if (file === root && !directory) throw Error(`refusing to remove ${file}: not a directory`);
    const check = () => {
      checkParent?.();
      const now = lstatSync(file, { bigint: true });
      if (now.dev !== before.dev || now.ino !== before.ino || now.isDirectory() !== directory) throw Error(`${file} was replaced`);
    };
    if (directory) {
      check();
      for (const name of readdirSync(file)) visit(path.join(file, name), check);
    }
    entries.push({ file, check, directory });
  }
  visit(root);
  return entries;
}
function removeTree(dir, entries = planRemoval(dir)) {
  for (const entry of entries) entry.check();
  for (const { file, check, directory } of entries) {
    check();
    if (directory) rmdirSync(file); else unlinkSync(file);
  }
}
function retire(c, app, log, { beforeUnregister, beforeRemoval }) {
  assertRemovableBundle(c, app);
  const entries = planRemoval(app);
  assertNoSymlinks(c.home, c.retiredDir);
  mkdirSync(c.retiredDir, { recursive: true, mode: 0o700 });
  const target = path.join(c.retiredDir, `${path.basename(app, '.app')}.${stamp()}.${randomBytes(3).toString('hex')}${RETIRED}`);
  archiveApp(app, target);
  try {
    assertRemovableBundle(c, app);
    beforeUnregister();
    entries.at(-1).check(); // The root is last in removal order. Check it before unregistering too.
    spawnSync(c.lsregister, ['-u', app], { stdio: 'ignore' });
    beforeRemoval?.();
    assertNoSymlinks(c.home, path.dirname(app));
    removeTree(app, entries);
  } catch (error) {
    throw Error(`${error.message}; retirement stopped, remaining entries left at ${app}; archive kept at ${target}`);
  }
  log(`retired ${app} -> ${target}`);
  const dir = path.dirname(app);
  if (c.formerAppsDirs.includes(dir) && !readdirSync(dir).length) { rmdirSync(dir); log(`removed empty ${dir}`); }
}

/** One snapshot covers loaded jobs across domains, including jobs that are loaded but not running. */
function assertUnreferenced(c, app) {
  // dumpstate is diagnostic output. Require the domain and service framing before using it as evidence.
  // Keep its contents (which may include environment values) out of both logs and exception output.
  const fail = () => { throw Error('cannot verify loaded launchd jobs: launchctl dumpstate failed or its format is unrecognized'); };
  const { stdout, status } = spawnSync(c.launchctl, ['dumpstate'], { encoding: 'utf8', maxBuffer: 32 * 1024 * 1024, stdio: ['ignore', 'pipe', 'ignore'] });
  if (status !== 0 || !stdout?.trimEnd().endsWith('\n}')) fail();
  const scopes = new Set();
  let services = 0;
  const appPath = realpathSync(app).toLowerCase();
  const bundleId = c.id.toLowerCase();
  const references = line => {
    const value = line.trim();
    const folded = value.toLowerCase();
    if (folded.includes(appPath) || folded.includes(bundleId)) return true;
    const file = value.match(/^(?:program|path|bundle path) = (\/.*)$/)?.[1] ?? value;
    if (!path.isAbsolute(file)) return false;
    try {
      const resolved = realpathSync(file).toLowerCase();
      return resolved === appPath || resolved.startsWith(appPath + path.sep);
    } catch { return false; }
  };
  for (const [, domain, label, body] of stdout.matchAll(/^(system|(?:gui|user|pid)\/\d+)(?:\/(.+?))? = \{\n([\s\S]*?)^\}$/gm)) {
    if (!label) {
      if (/^\tservice count = \d+$/m.test(body)) scopes.add(domain);
      continue;
    }
    if (!/^\tdomain = /m.test(body) || !/^\tstate = /m.test(body) || !/^\tpath = /m.test(body)) fail();
    services++;
    if (label === c.job.label) throw Error(`refusing to retire ${app}: ${domain}/${label} is loaded`);
    if (body.split('\n').some(references)) throw Error(`refusing to retire ${app}: ${domain}/${label} references it`);
  }
  if (!scopes.has('system') || !scopes.has(c.domain) || !scopes.has(`user/${process.getuid()}`) ||
      !services || services !== (stdout.match(/^\tdomain = /gm)?.length ?? 0)) fail();
}

/** Archive a retired label's bundle without reading, rewriting or loading any installed plist. */
function retireJob(c, options, log = console.log) {
  const app = path.join(c.appsDir, options.retire);
  const work = () => {
    assertNoSymlinks(c.home, app);
    try { lstatSync(app); } catch (error) {
      if (error.code !== 'ENOENT') throw error;
      log(`${app} is already absent`);
      return;
    }
    assertRemovableBundle(c, app);
    assertNoSymlinks(c.home, c.retiredDir);
    const checkLoaded = () => assertUnreferenced(c, app);
    checkLoaded();
    if (options['dry-run']) { log(`dry run: would archive ${app} under ${c.retiredDir} and remove the bundle`); return; }
    retire(c, app, log, { beforeUnregister: checkLoaded });
  };
  if (options['dry-run']) return work();
  assertNoSymlinks(c.home, c.backupsDir);
  return withLock(c, work);
}

/**
 * Move an adopted job onto the manifest's appsDir, name and icon: build (or reuse) the app there, re-point the
 * plist inside the same backup/lock/recovery transaction as adopt, reload, then retire the old app.
 */
export function relocate(c, options, log = console.log) {
  if (options['dry-run']) return relocateLocked(c, options, log);
  return withLock(c, () => {
    // An owner installer may still need the old launcher for rollback.
    const marker = claimInstall(c.plist);
    try { return relocateLocked(c, options, log); }
    finally { rmdirSync(marker); rmdirSync(path.dirname(marker)); }
  });
}
function relocateLocked(c, options, log) {
  const current = readJob(c.plist);
  if (current.label !== c.job.label) throw Error(`${c.plist}: Label is ${current.label}`);
  const argv0 = current.args[0];
  const app = appInfo(c);
  const strays = strayApps(c);
  let program, state;
  if (argv0 === c.launcher) {
    if (!app?.verified || app.id !== c.id || app.name !== c.job.name || !current.associations.includes(c.id)) throw Error(`${c.job.label} points at ${c.launcher} with different bytes; reconcile by hand`);
    assertHostFits(c, c.app, app);
    state = 'already-relocated'; program = app.program;
  } else {
    const oldApp = argv0.endsWith(LAUNCHER_TAIL) ? argv0.slice(0, -LAUNCHER_TAIL.length) : undefined;
    if (!oldApp || !strays.includes(oldApp)) throw Error(`${c.job.label} does not run one of its job apps outside ${c.appsDir} (${argv0}); adopt it instead`);
    const source = readAppInfo(oldApp);
    // The source's program is what a rebuild would embed: a source built for another host is refused too.
    assertHostFits(c, oldApp, source);
    program = source.program;
    if (app) assertHostFits(c, c.app, app);
    if (app && !(app.verified && app.id === c.id && app.name === c.job.name && app.program === program)) throw Error(`existing ${c.app} differs (signature, identifier, name or program); refusing to reuse or replace it`);
    state = app ? 'reuse-app' : 'build';
  }
  const icon = state === 'build' ? iconFile(c) : undefined;
  log(`relocate ${c.job.label}  host: ${c.host}  state: ${state}`);
  log(`app: ${c.app}  icon: ${icon ?? (state === 'build' ? 'builder default' : 'kept')}  program: ${program}`);
  if (state !== 'already-relocated') log(`ProgramArguments[0]: ${argv0} -> ${c.launcher}`);
  log(`retire: ${strays.length ? strays.join(', ') : 'nothing'}`);
  if (options['dry-run']) { log('dry run: would build, register, back up, re-point, reload and retire'); return state; }
  // Registration and archiving can each outlive a change by another writer.
  // Pin the bytes we validated (or published), never a fresh, unverified read.
  let expected = current.bytes;
  const checkSelection = () => {
    if (!lstatOrUndefined(c.plist)?.isFile() || !readFileSync(c.plist).equals(expected)) {
      throw conflict(`${c.plist} changed during relocation; the newer file was left in place`);
    }
  };
  if (state === 'build') log(buildApp(c, program, icon, options));
  registerApp(c);
  checkSelection();
  if (state !== 'already-relocated') {
    const patched = repointedPlist(c, c.launcher, current);
    const backup = saveCopy(c, 'backup', current.bytes);
    log(`backup: ${backup}`);
    const candidate = path.join(c.backupsDir, `${c.job.label}.${stamp()}.${randomBytes(3).toString('hex')}.candidate.plist`);
    writePrivate(candidate, patched);
    try {
      command('/usr/bin/plutil', ['-lint', candidate]);
      swapAndReload(c, candidate, backup, log); // on failure the old plist and old app are both still in place
      expected = Buffer.from(patched);
    } finally { unlinkSync(candidate); }
  }
  for (const stray of strays) {
    checkSelection();
    retire(c, stray, log, { beforeUnregister: checkSelection, beforeRemoval: checkSelection });
  }
  if (strays.length) registerApp(c); // the new app is again the only registered bundle for this id
  log(`relocated ${c.job.label}`);
  return state;
}

/**
 * Why this job's app must not start `program`, or undefined if it may: it has to be an existing executable file,
 * outside the jobs app folders, and not the launcher of any of `apps` (this job's bundles; a missing one is skipped).
 * The one rule for a new target, an archived one, and either of them again right before the job starts.
 */
function whyNotStartable(c, program, apps) {
  if (!isExecutableFile(program)) return `${program} is not an existing executable file on this host`;
  const real = realpathSync(program);
  const folders = [c.appsDir, ...c.formerAppsDirs].flatMap(dir => [dir, canonical(dir)]).map(dir => dir.toLowerCase() + path.sep);
  if ([program, real].some(file => folders.some(dir => file.toLowerCase().startsWith(dir)))) return `${program} is inside a jobs app folder (a launcher would start a launcher)`;
  // A hard link has neither the launcher's path nor a symlink to follow: only the file itself gives it away.
  const target = lstatSync(real, { bigint: true });
  for (const app of apps) {
    const launcher = lstatSync(path.join(app, LAUNCHER_TAIL.slice(1)), { bigint: true, throwIfNoEntry: false });
    if (launcher && target.dev === launcher.dev && target.ino === launcher.ino) return `${program} is a hard link to this job's own launcher`;
  }
  return undefined;
}
function assertReprogramTarget(c, program) {
  // The builder records path.resolve(program): anything it would respell is refused, so the record is the path given.
  if (!path.isAbsolute(program) || path.resolve(program) !== program || /[\x00-\x1f]/.test(program)) throw Error(`--reprogram needs a plain absolute path (no .., no // or trailing slash, no control characters): ${program}`);
  const why = whyNotStartable(c, program, [c.app]);
  if (why) throw Error(`${why}; nothing changed`);
  checkLocalInterpreter(program, c.job.interpreter);
}
/**
 * Change the program an adopted job's app starts. The program is compiled into the signed launcher, so this builds a
 * new app beside the old one and exchanges them in swapAndReload's transaction. The launcher path stays the same, so
 * the plist is not rewritten at all.
 */
export function reprogram(c, options, log = console.log) {
  return options['dry-run'] ? reprogramLocked(c, options, log) : withLock(c, () => reprogramLocked(c, options, log));
}
function reprogramLocked(c, options, log) {
  const next = options.reprogram;
  // planAdoption verifies the installed app (signature, identifier, name, host, association) before calling it adopted.
  const plan = planAdoption(c);
  if (plan.state !== 'already-adopted') throw Error(`${c.job.label} does not start its own job app (${plan.current.args[0]}); adopt it first; nothing changed`);
  assertNoSymlinks(c.home, c.app);
  if (!verifiedJobApp(c.app, c.id, c.host)) throw Error(`${c.app} is not a complete, signed job app ${c.id}; nothing changed`);
  assertReprogramTarget(c, next);
  log(`reprogram ${c.job.label}  host: ${c.host}  app: ${c.app}`);
  log(`old program: ${plan.program}`);
  log(`new program: ${next}`);
  if (plan.program === next) { log('the app already records this program; nothing to do, no restart'); return 'unchanged'; }
  const icon = iconFile(c);
  if (options['dry-run']) {
    log(`restart: ${loaded(c) ? 'yes, the job is loaded and would be reloaded' : 'no, the job is not loaded and would stay unloaded'}`);
    log('dry run: would build and sign the new app, archive the old one, exchange them and leave the plist as it is; nothing was written');
    return 'planned';
  }
  const staging = path.join(c.appsDir, `.reprogram-${randomBytes(4).toString('hex')}`);
  mkdirSync(staging, { mode: 0o700 });
  withStaging(staging, log, () => {
    buildApp(c, next, icon, options, staging);
    const staged = path.join(staging, path.basename(c.app));
    const built = verifiedJobApp(staged, c.id, c.host) ? readAppInfo(staged) : undefined;
    if (built?.program !== next || built.name !== c.job.name) throw Error(`the new app for ${c.job.label} does not verify; nothing changed`);
    // The bytes planAdoption validated, not a new read: an edit made during the build is a conflict, not the new truth.
    const original = bundleKey(c.app);
    const pending = savePending(c, plan.current.bytes);
    try { swapBundleAndReload(c, { app: c.app, staged, next: pending, restore: pending, original }, log); }
    catch (error) {
      if (error.keepStaging) throw error; // The old app is not back: the pending pair is what --rollback recovers from.
      const failed = settledName(pending, 'failed');
      try { renameSync(pending, failed); } catch (problem) { throw Error(`${error.message}; could not set ${pending} aside (${problem.message}): move it away before the next --rollback`); }
      throw Error(error.message.replaceAll(pending, failed));
    }
    const backup = settledName(pending, 'backup');
    try { renameSync(pending, backup); log(`backup: ${backup} and ${appArchive(backup)}`); }
    catch (error) { log(`WARNING: could not rename ${pending} (${error.message}); --rollback still uses it, as an interrupted run`); }
  });
  log(`reprogrammed ${c.job.label}: ${plan.program} -> ${next}`);
  return 'reprogrammed';
}

/**
 * Restore the newest backup; the replaced plist is kept beside it, never deleted. A backup made by --reprogram also
 * restores its archived app, and the replaced app is archived beside the replaced plist. A pending pair that is newer
 * than every backup means a --reprogram was cut short: it is restored once, then removed (see savePending).
 */
export function rollback(c, options, log = console.log) {
  return options['dry-run'] ? rollbackLocked(c, options, log) : withLock(c, () => rollbackLocked(c, options, log));
}
function rollbackLocked(c, options, log) {
  const prefix = `${c.job.label}.`;
  const backups = existsSync(c.backupsDir) ? readdirSync(c.backupsDir).filter(f => f.startsWith(prefix) && (f.endsWith('.backup.plist') || f.endsWith(PENDING))).sort() : [];
  if (!backups.length) throw Error(`no backup for ${c.job.label} in ${c.backupsDir}`);
  const newest = path.join(c.backupsDir, backups.at(-1));
  if (readJob(newest).label !== c.job.label) throw Error(`${newest} is not a ${c.job.label} plist`);
  command('/usr/bin/plutil', ['-lint', newest]);
  // Same guard as adoption: a regular plist for this label, no Program/BundleProgram override.
  const current = readJob(c.plist);
  if (current.label !== c.job.label) throw Error(`${c.plist}: Label is not ${c.job.label}`);
  log(`rollback ${c.job.label}: restore ${newest}`);
  const interrupted = newest.endsWith(PENDING);
  if (interrupted) log('a --reprogram did not finish; this restores the app and plist it had saved. To go back further, run --rollback again afterwards');
  // The restored definition must have a working program BEFORE any plist change. After --relocate the backup points
  // at the old app, which was retired (or, if its removal failed midway, left partial): restore it from its archive
  // through a staging copy that is verified before it replaces anything or the archive is discarded (Codex r1).
  const target = readJob(newest).args[0];
  const oldApp = target.endsWith(LAUNCHER_TAIL) ? target.slice(0, -LAUNCHER_TAIL.length) : undefined;
  let restore;
  // A --reprogram backup restores its own archived app even though the app in place is intact: same path, other program.
  const reprogrammed = Boolean(oldApp) && (interrupted || newest.endsWith('.reprogram.backup.plist'));
  // An intact old app built for another host is refused outright (never moved aside or replaced from an archive).
  if (oldApp && verifiedJobApp(oldApp, c.id)) assertHostFits(c, oldApp);
  if (oldApp && (reprogrammed || !verifiedJobApp(oldApp, c.id))) {
    if (![...c.formerAppsDirs, c.appsDir].includes(path.dirname(oldApp))) throw Error(`${newest} runs ${oldApp}, outside the apps folders; not restoring it`);
    if (reprogrammed) {
      assertNoSymlinks(c.home, oldApp);
      if (!existsSync(appArchive(newest))) throw Error(`${newest} was saved by --reprogram but its app archive ${appArchive(newest)} is missing; nothing changed`);
      restore = { archive: appArchive(newest), scratchIn: c.appsDir };
    } else {
      const archive = existsSync(c.retiredDir)
        ? readdirSync(c.retiredDir).filter(f => f.startsWith(`${path.basename(oldApp, '.app')}.`) && f.endsWith(RETIRED)).sort().at(-1) : undefined;
      if (!archive) throw Error(`${newest} runs ${oldApp}, which is ${lstatOrUndefined(oldApp) ? 'incomplete' : 'gone'} and has no archive in ${c.retiredDir}; nothing changed`);
      restore = { archive: path.join(c.retiredDir, archive), scratchIn: c.retiredDir, partial: Boolean(lstatOrUndefined(oldApp)) };
    }
    log(`restore app: ${restore.archive} -> ${oldApp}${restore.partial ? ' (the incomplete copy is moved aside first)' : ''}`);
    // Verify the archived copy (signature, id and target host) while planning, in a private scratch folder, so a dry
    // run refuses exactly as the real run does (Codex r2 of #1450). A refusal or a dry run removes the scratch copy.
    restore.staging = path.join(restore.scratchIn, `.restore-${randomBytes(4).toString('hex')}`);
    mkdirSync(restore.staging, { mode: 0o700 });
    const archived = path.join(restore.staging, path.basename(oldApp));
    const fits = (() => {
      try { command('/usr/bin/ditto', ['-x', '-k', restore.archive, restore.staging]); return verifiedJobApp(archived, c.id, c.host); }
      catch { return false; }
    })();
    const program = fits ? readAppInfo(archived).program : undefined;
    const why = reprogrammed && fits ? whyNotStartable(c, program, [oldApp, archived]) : undefined;
    if (!fits || why || options['dry-run']) removeTree(restore.staging);
    if (!fits) throw Error(`${restore.archive} does not hold a complete, signed ${c.id} for host ${c.host}; nothing changed`);
    if (why) throw Error(`the app in ${restore.archive} must not be started: ${why}; nothing changed`);
    if (reprogrammed) log(`program: ${verifiedJobApp(oldApp, c.id) ? readAppInfo(oldApp).program : 'none (the app is missing or incomplete)'} -> ${program}`);
  } else if (!oldApp) {
    try { accessSync(target, constants.X_OK); } catch { throw Error(`${newest} runs ${target}, which is not an executable file; nothing changed`); }
  }
  if (options['dry-run']) { log(`dry run: would save the current plist${reprogrammed ? ' and app' : ''}, restore that backup and reload`); return newest; }
  if (reprogrammed) {
    withStaging(restore.staging, log, () => {
      const replaced = saveCopy(c, 'replaced', current.bytes);
      const original = bundleKey(oldApp, false);
      const hasApp = Boolean(original);
      if (hasApp) archiveApp(oldApp, appArchive(replaced));
      log(hasApp ? `current plist and app kept at ${replaced} and ${appArchive(replaced)}` : `current plist kept at ${replaced}; there was no app to keep`);
      swapBundleAndReload(c, { app: oldApp, staged: path.join(restore.staging, path.basename(oldApp)), next: newest, restore: replaced, original }, log);
      if (interrupted) {
        try { unlinkSync(newest); unlinkSync(appArchive(newest)); }
        catch (error) { log(`WARNING: could not remove ${newest} and its archive (${error.message}); remove them by hand`); }
      }
    });
    log(`rolled back ${c.job.label}`);
    // Rollback keeps the load state it finds. After a crash or a failed restore that is "not loaded".
    const state = serviceState(c);
    log(`${c.job.label} ${state}${state === 'is loaded' ? '' : `; to start it: launchctl bootstrap ${c.domain} '${c.plist}'`}`);
    return newest;
  }
  if (restore) {
    const { staging } = restore;
    const staged = path.join(staging, path.basename(oldApp));
    assertNoSymlinks(c.home, path.dirname(oldApp));
    mkdirSync(path.dirname(oldApp), { recursive: true });
    if (restore.partial) renameSync(oldApp, path.join(c.retiredDir, `${path.basename(oldApp, '.app')}.${stamp()}.partial`));
    renameSync(staged, oldApp);
    rmdirSync(staging);
    if (!verifiedJobApp(oldApp, c.id, c.host)) throw Error(`restored ${oldApp} does not verify; archive kept at ${restore.archive}`);
    unlinkSync(restore.archive);
    command(c.lsregister, ['-f', oldApp]);
  }
  const replaced = saveCopy(c, 'replaced', readFileSync(c.plist));
  log(`current plist kept at ${replaced}; app left installed at ${c.app}`);
  swapAndReload(c, newest, replaced, log);
  log(`rolled back ${c.job.label}`);
  return newest;
}

function isMain() {
  if (!process.argv[1]) return false;
  try { return realpathSync(process.argv[1]) === fileURLToPath(import.meta.url); }
  catch { return false; }
}

if (isMain()) {
  try {
    if (process.platform !== 'darwin') throw Error('macOS required');
    const options = parse(process.argv.slice(2));
    const c = context(options);
    // Finish unwinding both synchronous lock scopes when Ctrl-C interrupts a child.
    if (options.relocate) process.once('SIGINT', () => { process.exitCode = 130; });
    (options.retire ? retireJob : options.rollback ? rollback : options.relocate ? relocate : options.reprogram ? reprogram : adopt)(c, options);
  } catch (error) { console.error(`adopt-job-app: ${error.message}`); process.exitCode = 1; }
}
