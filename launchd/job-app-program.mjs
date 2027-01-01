// Installer step for owner-rendered LaunchAgents: a job listed in job-apps.json with a golems
// owner_installer gets its own signed, named app (build-job-app.mjs) as ProgramArguments[0] plus its
// AssociatedBundleIdentifiers entry, so Login Items shows "<Name>" with an icon instead of an `exec`
// tile. External installers opt in with installer_emits_app and --owner; failures leave their candidate
// untouched. Other golems jobs keep the named sh wrapper (named-program.mjs).
//   node launchd/job-app-program.mjs RENDERED.plist [--owner REPO]
// AIDEV-NOTE: installers call this INSTEAD of named-program.mjs on the freshly rendered candidate, so the
// app's fixed target is the original program (never the sh wrapper, which would hide an interpreter from
// build-job-app's name check). Hand-adopting these jobs with adopt-job-app.mjs is refused: the next
// install would revert it.
import { realpathSync, readFileSync, writeFileSync, mkdirSync } from 'node:fs';
import { spawnSync } from 'node:child_process';
import os from 'node:os';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import { buildJobApp } from './build-job-app.mjs';
import { builderArgs, context, iconFile, loadManifest, planAdoption, registerApp } from './adopt-job-app.mjs';
import { nameProgram } from './named-program.mjs';

/** True when the manifest says a golems installer renders this job's plist. */
export const golemsInstalled = job => typeof job?.owner_installer === 'string' && job.owner_installer.startsWith('golems ');

// Portable read of a rendered XML plist's Label (the same reading named-program.mjs uses), so the
// wrapper route runs no macOS-only command; the app route re-checks it with native plutil.
const unxml = s => s.replace(/&(lt|gt|quot|apos|amp);/g, (_, c) => ({ lt: '<', gt: '>', quot: '"', apos: "'", amp: '&' })[c]);
const portableLabel = text => unxml(text.match(/<key>Label<\/key>\s*<string>([^<]+)<\/string>/)?.[1] ?? '');
function nativeLabel(file) {
  const r = spawnSync('/usr/bin/plutil', ['-extract', 'Label', 'raw', '-o', '-', '--', file], { encoding: 'utf8' });
  if (r.status !== 0) throw Error(`${file}: no Label`);
  return r.stdout.replace(/\n$/, '');
}
function localHost(manifest) {
  const r = spawnSync('/usr/sbin/scutil', ['--get', 'LocalHostName'], { encoding: 'utf8' });
  const local = r.status === 0 ? r.stdout.trim() : '';
  return Object.entries(manifest.hosts).find(([, h]) => h.localHostName === local)?.[0];
}

/**
 * Patch the rendered candidate plist in place. Returns 'app' or 'wrapper'.
 * The app path runs only for the account's own HOME (launchd's gui domain belongs to the account);
 * a synthetic HOME falls back to the wrapper unless a test passes adhocForTest.
 * Explicit owner calls throw on that route so the owning installer retains its original plist.
 */
export function programForInstall(file, { env = process.env, host, owner, accountHome = os.userInfo().homedir, adhocForTest = false, log = m => console.error(m) } = {}) {
  const home = env.HOME;
  const manifest = loadManifest(env.JOB_APPS_MANIFEST || undefined);
  const text = readFileSync(file, 'utf8');
  const job = manifest.jobs.find(j => j.label === portableLabel(text));
  if (owner !== undefined) {
    if (owner !== job?.owner || !job?.owner_installer?.startsWith(`${owner} `) || !(golemsInstalled(job) || job.installer_emits_app === true)) {
      throw Error(`${owner} is not an enabled installer owner for ${portableLabel(text)}`);
    }
    if (job.deferred) throw Error(`${job.label} is deferred: ${job.deferred}`);
    if (job.privacy === 'needs-loader') throw Error(`${job.label} requires a protected loader before owner app installation`);
  } else if (job?.installer_emits_app && !golemsInstalled(job)) {
    throw Error(`${job.label} requires --owner ${job.owner}`);
  }
  const wrapper = reason => {
    // External installers own their fallback. A failed app conversion must never publish a golems wrapper.
    if (owner !== undefined) throw Error(reason || `${job.label} has no installer app`);
    if (reason) log(`job app: ${reason}; keeping the named wrapper`);
    writeFileSync(file, nameProgram(text, home));
    return 'wrapper';
  };
  // Portable and synthetic installs must choose the wrapper before the first native command.
  if (!golemsInstalled(job) && !(owner !== undefined && job.installer_emits_app)) return wrapper();
  if (adhocForTest && home === accountHome) throw Error('adhocForTest needs a synthetic HOME; installed jobs use the Developer ID identity');
  if (!adhocForTest && home !== accountHome) return wrapper(`${job.label} skipped (HOME is not the account home)`);
  if (process.platform !== 'darwin') throw Error('macOS required for a job app');
  host ??= localHost(manifest);
  if (!host || !job.hosts.includes(host)) return wrapper(`${job.label} has no app for host ${host ?? 'unknown'}`);
  if (nativeLabel(file) !== job.label) throw Error(`${file}: Label does not read the same natively; refusing`);
  // Same planning as a hand adoption, aimed at the candidate instead of the installed plist.
  const c = { ...context({ label: job.label, host, installer: true }, env), plist: file };
  const plan = planAdoption(c);
  if (plan.state === 'already-adopted') throw Error(`${file} already points at ${c.launcher}; render from source instead`);
  if (plan.state === 'build') {
    // This host has no signing identity. Keep reusing a matching signed app when one is present.
    if (host === 'm1' && job.label === 'com.golems.disk-keeper') return wrapper(`${job.label} needs local signing on ${host}`);
    mkdirSync(c.appsDir, { recursive: true });
    const icon = iconFile(c);
    log(buildJobApp([...builderArgs(c, plan.program), ...(icon ? ['--icon', icon] : []), ...(adhocForTest ? ['--adhoc-for-test'] : ['--sign', manifest.signingIdentity])]).trim());
  }
  registerApp(c);
  writeFileSync(file, buildJobApp([...builderArgs(c, plan.program), '--plist-patch', file]));
  log(`job app: ${job.label} -> ${c.launcher} (${plan.state === 'build' ? 'built' : 'reused'})`);
  return 'app';
}

function isMain() {
  if (!process.argv[1]) return false;
  try { return realpathSync(process.argv[1]) === fileURLToPath(import.meta.url); }
  catch { return false; }
}

if (isMain()) {
  try {
    const [file, flag, owner] = process.argv.slice(2);
    if (!file || !(process.argv.length === 3 || (process.argv.length === 5 && flag === '--owner' && owner))) throw Error('usage: node job-app-program.mjs RENDERED.plist [--owner REPO]');
    programForInstall(path.resolve(file), { owner });
  } catch (error) { console.error(`job-app-program: ${error.message}`); process.exitCode = 1; }
}
