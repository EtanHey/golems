import { accessSync, constants, copyFileSync, mkdirSync, readFileSync, realpathSync, readdirSync, lstatSync, unlinkSync, rmdirSync, mkdtempSync, statSync, writeFileSync } from 'node:fs';
import { spawnSync } from 'node:child_process';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
// Cyclic import (adopt-job-app imports buildJobApp): safe because each side only calls the other at run time.
import { loadManifest } from './adopt-job-app.mjs';

const here = path.dirname(fileURLToPath(import.meta.url));
function command(program, args, options = {}) {
  const result = spawnSync(program, args, { encoding: 'utf8', ...options });
  if (result.error || result.status !== 0) throw Error(`${program}: ${result.error?.message ?? result.stderr ?? result.signal}`);
  return result.stdout;
}
const xml = s => s.replace(/[<>&"']/g, c => ({ '<': '&lt;', '>': '&gt;', '&': '&amp;', '"': '&quot;', "'": '&apos;' })[c]);
function absolute(value, kind) {
  if (!value || !path.isAbsolute(value) || /[\x00-\x1f]/.test(value)) throw Error(`${kind} must be an absolute path without control characters`);
  return path.resolve(value);
}
function parse(args) {
  const options = {};
  for (let i = 0; i < args.length; i++) {
    const key = args[i];
    if (['--adhoc-for-test', '--allow-interpreter'].includes(key)) { options[key] = true; continue; }
    if (!['--label', '--name', '--program', '--icon', '--out', '--sign', '--plist-patch', '--for-host'].includes(key) || !args[i + 1] || args[i + 1].startsWith('--')) throw Error(`invalid option or missing value: ${key}`);
    options[key] = args[++i];
  }
  if (!/^[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)+$/.test(options['--label'] ?? '')) throw Error('label must be a reverse-DNS identifier');
  if (!options['--name']?.trim() || /[/\x00-\x1f:]/.test(options['--name']) || ['.', '..'].includes(options['--name'])) throw Error('invalid name');
  const interpreter = value => /^(?:ba|z|k|da|a|c|tc)?sh$|^(?:python(?:\d+(?:\.\d+)*)?|bun|node(?:js)?|pypy\d*|perl|ruby|php|lua|deno|fish|osascript|env|xargs|awk)$/i.test(path.basename(value));
  let isInterpreter;
  if (options['--for-host']) {
    // Build-only for another Mac: the program lives there, so nothing about it can be checked here. Take the literal
    // path exactly as that host's plist spells it; the target host's adopter checks it exists before adopting.
    const program = options['--program'];
    if (!program || !path.isAbsolute(program) || /[\x00-\x1f]/.test(program) || path.posix.normalize(program) !== program || program.endsWith('/') || program.split('/').includes('..')) {
      throw Error('--for-host program must be a literal absolute path (no .., no // or trailing slash, no control characters)');
    }
    if (options['--plist-patch']) throw Error('--for-host builds only; adopt on the target host with adopt-job-app.mjs');
    const job = forHostJob(options);
    // No realpath on this Mac: trust the manifest's interpreter flag as well as the name.
    isInterpreter = job.interpreter || interpreter(program);
  } else {
    options['--program'] = absolute(options['--program'], 'program');
    try { accessSync(options['--program'], constants.X_OK); if (!statSync(options['--program']).isFile()) throw Error('not a file'); }
    catch { throw Error('program must be an existing executable file'); }
    isInterpreter = interpreter(options['--program']) || interpreter(realpathSync(options['--program']));
  }
  if (isInterpreter) {
    if (!options['--allow-interpreter']) throw Error('bare interpreter target requires --allow-interpreter');
    console.error('WARNING: bare interpreter; arguments remain caller-controlled. NEVER grant this app Full Disk Access, Accessibility or other privacy access.');
  }
  options['--out'] = absolute(options['--out'], 'out');
  if (options['--sign']) options['--sign'] = options['--sign'].trim();
  if (options['--sign'] === '-' && !options['--adhoc-for-test']) throw Error('ad-hoc requires --adhoc-for-test');
  if (options['--adhoc-for-test'] && options['--sign']) throw Error('use either --sign or --adhoc-for-test');
  if (!options['--plist-patch'] && !options['--adhoc-for-test'] && !options['--sign']?.trim()) throw Error('signing identity required: --sign IDENTITY (or --adhoc-for-test)');
  if (options['--icon']) {
    options['--icon'] = absolute(options['--icon'], 'icon');
    if (!/\.(png|icns)$/i.test(options['--icon']) || !statSync(options['--icon']).isFile()) throw Error('icon must be a PNG or ICNS file');
  }
  return options;
}
/** The manifest job a --for-host build is for; refuses any job that host's adopter would refuse to hand-adopt. */
function forHostJob(options) {
  const host = options['--for-host'];
  const manifest = loadManifest();
  if (!Object.hasOwn(manifest.hosts, host)) throw Error(`--for-host ${host} is not a manifest host`);
  const job = manifest.jobs.find(j => j.label === options['--label']);
  if (!job) throw Error(`${options['--label']} is not in the job-apps manifest`);
  if (!job.hosts.includes(host)) throw Error(`${job.label} is not listed for host ${host}`);
  if (job.name !== options['--name']) throw Error(`--name must be the manifest name: ${job.name}`);
  if (job.deferred) throw Error(`${job.label} is deferred: ${job.deferred}`);
  if (job.owner_installer) throw Error(`${job.label} is installed by ${job.owner_installer}, which emits its app itself`);
  if (job.privacy === 'needs-loader') throw Error(`${job.label} requires a protected loader first`);
  return job;
}
function readPlist(file) {
  // Native plist conversion preserves types (dates/data included), unlike a JSON roundtrip.
  return command('/usr/bin/plutil', ['-convert', 'xml1', '-o', '-', '--', file]);
}
function patchPlist(file, launcher, id, label, program) {
  // Edit stdin with native key paths; nested keys and plist value types survive.
  let text = readPlist(file);
  const extract = key => command('/usr/bin/plutil', ['-extract', key, 'json', '-o', '-', '--', '-'], { input: text });
  const sourceLabel = command('/usr/bin/plutil', ['-extract', 'Label', 'raw', '-n', '-o', '-', '--', '-'], { input: text });
  const args = JSON.parse(extract('ProgramArguments'));
  if (sourceLabel !== label || !Array.isArray(args) || !args.length || args.some(x => typeof x !== 'string') || ![program, launcher].includes(args[0])) throw Error('plist label/program does not match this app');
  for (const key of ['Program', 'BundleProgram']) {
    const probe = spawnSync('/usr/bin/plutil', ['-extract', key, 'xml1', '-o', '-', '--', '-'], { input: text });
    if (probe.status === 0) throw Error(`${key} overrides ProgramArguments`);
  }
  args[0] = launcher;
  text = command('/usr/bin/plutil', ['-replace', 'ProgramArguments', '-json', JSON.stringify(args), '-o', '-', '--', '-'], { input: text });
  const existing = spawnSync('/usr/bin/plutil', ['-extract', 'AssociatedBundleIdentifiers', 'xml1', '-o', '-', '--', '-'], { input: text, encoding: 'utf8' });
  const associations = existing.status === 0 ? JSON.parse(extract('AssociatedBundleIdentifiers')) : [];
  if (!Array.isArray(associations) || associations.some(x => typeof x !== 'string')) throw Error('AssociatedBundleIdentifiers must be an array of strings');
  if (!associations.includes(id)) associations.push(id);
  return command('/usr/bin/plutil', ['-replace', 'AssociatedBundleIdentifiers', '-json', JSON.stringify(associations), '-o', '-', '--', '-'], { input: text });
}
function verifiedInfo(app) {
  command('/usr/bin/codesign', ['--verify', '--strict', app]);
  return JSON.parse(command('/usr/bin/plutil', ['-convert', 'json', '-o', '-', '--', path.join(app, 'Contents/Info.plist')]));
}
// Compare verified signatures, since --sign can select the same identity by different names.
function signingIdentity(app) {
  const result = spawnSync('/usr/bin/codesign', ['--display', '--verbose=4', app], { encoding: 'utf8' });
  if (result.status === 0) {
    // codesign writes display details to stderr, with the leaf authority first.
    const team = /^TeamIdentifier=(.+)$/m.exec(result.stderr)?.[1];
    const authority = /^Authority=(.+)$/m.exec(result.stderr)?.[1];
    if (/^Signature=adhoc$/m.test(result.stderr)) {
      if (!authority && team === 'not set') return 'adhoc';
    } else if (authority && team && team !== 'not set') {
      return `${team}\n${authority}`;
    }
  }
  throw Error(`cannot determine signing identity of ${app}, refusing replacement`);
}
function checkRebuild(destination, id, options) {
  const previous = lstatSync(destination, { throwIfNoEntry: false, bigint: true });
  if (!previous) return;
  if (!previous.isDirectory()) throw Error(`refusing to replace non-directory or symlink: ${destination}`);
  const info = verifiedInfo(destination);
  if (info.CFBundleIdentifier !== id || info.CFBundleName !== options['--name'] ||
      info.CFBundleExecutable !== 'JobLauncher' || info.JobLauncherProgram !== options['--program'] ||
      info.JobLauncherTargetHost !== options['--for-host']) throw Error('existing app metadata differs');
  return { dev: previous.dev, ino: previous.ino, signer: signingIdentity(destination) };
}

export function buildJobApp(args) {
  const o = parse(args);
  if (process.platform !== 'darwin') throw Error('macOS with Command Line Tools, plutil, sips and codesign required');
  const destination = path.join(o['--out'], `${o['--name']}.app`);
  const launcher = path.join(destination, 'Contents/MacOS/JobLauncher');
  const id = `${o['--label']}.app`;
  if (o['--plist-patch']) {
    const actual = verifiedInfo(destination);
    if (actual.CFBundleIdentifier !== id || actual.JobLauncherProgram !== o['--program']) throw Error('existing app metadata differs');
    return patchPlist(absolute(o['--plist-patch'], 'plist'), launcher, id, o['--label'], o['--program']);
  }
  mkdirSync(o['--out'], { recursive: true });
  const previous = checkRebuild(destination, id, o);
  // Stage on the destination volume so publication is a single rename or exchange.
  const build = mkdtempSync(path.join(o['--out'], '.job-build-'));
  return withBuildCleanup(build, () => {
    const app = path.join(build, path.basename(destination));
    const stagedLauncher = path.join(app, 'Contents/MacOS/JobLauncher');
    mkdirSync(path.dirname(stagedLauncher), { recursive: true });
    const resources = path.join(app, 'Contents/Resources'); mkdirSync(resources);
    const compiler = { env: { ...process.env, TMPDIR: build } };
    // Octal-escape each UTF-8 byte: quotes, backslashes, trigraphs and Unicode are data.
    const literal = [...Buffer.from(o['--program'])].map(b => '\\' + b.toString(8).padStart(3, '0')).join('');
    const source = path.join(build, 'JobLauncher.c');
    writeFileSync(source, `static const char target[] = "${literal}";\n${readFileSync(path.join(here, 'JobLauncher.c'), 'utf8')}`);
    command('/usr/bin/xcrun', ['clang', '-Wall', '-Wextra', '-Werror', '-O2', '-arch', 'arm64', '-arch', 'x86_64', '-mmacosx-version-min=11.0', source, '-o', stagedLauncher], compiler);
    const fields = { CFBundleIdentifier: id, CFBundleName: o['--name'], CFBundleDisplayName: o['--name'], CFBundleExecutable: 'JobLauncher', CFBundlePackageType: 'APPL', CFBundleVersion: '1', CFBundleShortVersionString: '1.0', CFBundleIconFile: 'JobIcon.icns', JobLauncherProgram: o['--program'], ...(o['--for-host'] ? { JobLauncherTargetHost: o['--for-host'] } : {}), LSMinimumSystemVersion: '11.0' };
    writeFileSync(path.join(app, 'Contents/Info.plist'), `<?xml version="1.0" encoding="UTF-8"?>\n<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">\n<plist version="1.0"><dict>${Object.entries(fields).map(([k, v]) => `<key>${k}</key><string>${xml(v)}</string>`).join('')}<key>LSUIElement</key><true/></dict></plist>\n`);
    const icon = path.join(resources, 'JobIcon.icns');
    if (o['--icon']?.toLowerCase().endsWith('.icns')) copyFileSync(o['--icon'], icon);
    else {
      const png = path.join(build, 'icon.png');
      command('/usr/bin/sips', ['-z', '128', '128', o['--icon'] ?? path.join(here, 'job-icon.png'), '--out', png]);
      const bytes = readFileSync(png);
      const header = Buffer.alloc(16); header.write('icns'); header.writeUInt32BE(bytes.length + 16, 4); header.write('ic07', 8); header.writeUInt32BE(bytes.length + 8, 12);
      writeFileSync(icon, Buffer.concat([header, bytes]));
    }
    command('/usr/bin/codesign', ['--force', '--options', 'runtime', ...(o['--adhoc-for-test'] ? ['--timestamp=none'] : ['--timestamp']), '--sign', o['--adhoc-for-test'] ? '-' : o['--sign'], app]);
    command('/usr/bin/codesign', ['--verify', '--strict', app]);
    if (previous && previous.signer !== signingIdentity(app)) throw Error('existing app signing identity differs, refusing replacement');
    // Node's rename cannot atomically replace a nonempty directory. After a swap
    // the old bundle is inside build, so normal scratch cleanup owns it.
    const publish = path.join(build, 'publish');
    command('/usr/bin/xcrun', ['clang', '-Wall', '-Wextra', '-Werror', path.join(here, 'PublishJobApp.c'), '-o', publish], compiler);
    command(publish, [app, destination, ...(previous ? [String(previous.dev), String(previous.ino)] : [])]);
    if (o['--for-host']) return `Bundle identifier: ${id}\nTarget host: ${o['--for-host']} (Info.plist JobLauncherTargetHost); fixed target: ${JSON.stringify(o['--program'])}\nBuild only: copy the sealed app to ${o['--for-host']}, then run adopt-job-app.mjs ${o['--label']} --host ${o['--for-host']} there\n`;
    return `Bundle identifier: ${id}\nAdoption: ProgramArguments[0] := ${JSON.stringify(launcher)}; AssociatedBundleIdentifiers += ${JSON.stringify(id)}\n`;
  });
}
/** Preserve a failed build's error even when its scratch cleanup also fails. */
export function withBuildCleanup(directory, build, cleanup = removeBuildFiles) {
  let failed = false;
  let original;
  try { return build(); }
  catch (error) { failed = true; original = error; throw error; }
  finally {
    try { cleanup(directory); }
    catch (error) {
      console.error(`build-job-app: cleanup failed: ${error.message}${failed ? `; original build error: ${original?.message ?? original}` : ''}`);
      if (!failed) throw error;
    }
  }
}

function removeBuildFiles(directory) {
  for (const name of readdirSync(directory)) {
    const file = path.join(directory, name);
    if (lstatSync(file).isDirectory()) removeBuildFiles(file); else unlinkSync(file);
  }
  rmdirSync(directory);
}
if (process.argv[1] && path.resolve(process.argv[1]) === fileURLToPath(import.meta.url)) {
  try { process.stdout.write(buildJobApp(process.argv.slice(2))); }
  catch (error) { console.error(`build-job-app: ${error.message}`); process.exitCode = 1; }
}
