import { spawnSync } from 'node:child_process';
import { randomUUID } from 'node:crypto';
import { copyFileSync, existsSync, mkdirSync, mkdtempSync, readFileSync, realpathSync, renameSync, rmSync, writeFileSync } from 'node:fs';
import { homedir, userInfo } from 'node:os';
import { dirname, isAbsolute, join } from 'node:path';
import { lstatSync, readdirSync, rmdirSync, unlinkSync } from 'node:fs';
import { isDeepStrictEqual } from 'node:util';
import { pathToFileURL } from 'node:url';
import { launchctl, loadJob, unloadJob, xml } from './fleet-jobs.mjs';
import { machineHost } from './machine-host.mjs';

// Legacy releases and standalone hook fixtures can omit boundary tooling.
const boundaryModule = new URL('../ci/boundary-clones.mjs', import.meta.url);
const { stableNodePath = node => node } = existsSync(boundaryModule) ? await import(boundaryModule) : {};

const LOCAL_VERSION = '0.1.0';
const FRONT_VERSION = '3.47.0';
const HOST = '127.0.0.1';
const API_PORT = '3912';
const MCP_PORT = '3913';
const API_URL = `http://${HOST}:${API_PORT}`;
const MCP_URL = `http://${HOST}:${MCP_PORT}`;

export function managesFirecrawl(manifest, profile) {
  return profile === 'client' && manifest.firecrawl_hosts?.includes('m1') === true && machineHost() === 'm1';
}

export function firecrawlLayout(home, node, tailnetName) {
  const root = join(home, '.golems/firecrawl');
  const runtimeHome = join(root, 'home');
  const cargoRoot = join(root, `local-${LOCAL_VERSION}`);
  const frontRoot = join(root, `mcp-${FRONT_VERSION}`);
  const local = join(cargoRoot, 'bin/firecrawl-local');
  const front = join(frontRoot, 'node_modules/firecrawl-mcp/dist/index.js');
  const logs = join(home, 'Library/Logs/golems/firecrawl');
  const jobs = [
    { name: 'firecrawl-serve', readiness: API_URL + '/health',
      args: ['FIRECRAWL_CLOUD=off', local, 'serve', '--host', HOST, '-p', API_PORT] },
    { name: 'firecrawl-mcp', readiness: MCP_URL + '/ready',
      args: ['HTTP_STREAMABLE_SERVER=true', `HOST=${HOST}`, `PORT=${MCP_PORT}`, `FIRECRAWL_API_URL=${API_URL}`,
        ...(tailnetName ? [`FIRECRAWL_MCP_ALLOWED_HOSTS=${tailnetName}`] : []),
        'FIRECRAWL_NO_SEARCH_FEEDBACK=true', 'FIRECRAWL_NO_ENDPOINT_FEEDBACK=true', 'FIRECRAWL_MCP_LIBRARY_SKILLS=false', stableNodePath(node), front] },
    { name: 'firecrawl-watch', interval: 300,
      args: ['/usr/bin/python3', '-I', '-B', join(home, '.golems/current/scripts/fleet/firecrawl-watch.py')] },
  ].map(job => {
    const label = 'com.golems.' + job.name;
    // Keep launchd's SSH agent socket for the watcher's inbox relay.
    const args = ['/usr/bin/env', ...(job.interval ? [] : ['-i']), `HOME=${job.interval ? home : runtimeHome}`, 'PATH=/usr/bin:/bin', ...job.args];
    const log = join(logs, job.name + '.log');
    const text = `<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>Label</key><string>${label}</string>
  <key>ProgramArguments</key>
  <array>
    ${args.map(arg => `<string>${xml(arg)}</string>`).join('\n    ')}
  </array>
  <key>WorkingDirectory</key><string>${xml(runtimeHome)}</string>
  ${job.interval ? `<key>StartInterval</key><integer>${job.interval}</integer>
  <key>Nice</key><integer>10</integer>
  <key>LowPriorityIO</key><true/>
  <key>ProcessType</key><string>Background</string>` : `<key>RunAtLoad</key><true/>
  <key>KeepAlive</key><true/>`}
  <key>StandardOutPath</key><string>${xml(log)}</string>
  <key>StandardErrorPath</key><string>${xml(log)}</string>
</dict>
</plist>
`;
    return { ...job, label, path: join(home, 'Library/LaunchAgents', label + '.plist'), text };
  });
  return { root, runtimeHome, cargoRoot, frontRoot, local, front, logs, jobs };
}

const read = file => existsSync(file) ? readFileSync(file, 'utf8') : null;
const launchDomain = () => `gui/${process.getuid()}`;
const actualHome = home => realpathSync(home) === realpathSync(userInfo().homedir);
const stableNode = () => ['/opt/homebrew/bin/node', '/usr/local/bin/node', process.execPath].find(existsSync);

export function createTailscaleCommand({
  candidates = ['/usr/local/bin/tailscale', '/opt/homebrew/bin/tailscale', '/Applications/Tailscale.app/Contents/MacOS/Tailscale'],
  exists = existsSync, spawn = spawnSync,
} = {}) {
  return args => {
    const binary = candidates.find(file => isAbsolute(file) && exists(file));
    if (!binary) return { status: null };
    return spawn(binary, args, { encoding: 'utf8', timeout: 15_000, env: {} });
  };
}

const tailscale = createTailscaleCommand();

function tailscaleJson(command, args) {
  const result = command([...args, '--json']);
  if (result.status !== 0) throw new Error(`tailscale ${args.join(' ')} unavailable`);
  let value;
  try { value = JSON.parse(result.stdout); }
  catch { throw new Error('invalid Tailscale JSON state'); }
  if (!value || typeof value !== 'object' || Array.isArray(value)) throw new Error('unexpected Tailscale JSON state');
  return value;
}

const portKeys = section => Object.keys(section ?? {}).filter(key => key.endsWith(':' + MCP_PORT));
const usesPort = config => Object.hasOwn(config?.TCP ?? {}, MCP_PORT) ||
  Boolean(portKeys(config?.Web).length || portKeys(config?.AllowFunnel).length);

export function inspectFirecrawlServe(command = tailscale) {
  let hostname, config;
  try {
    const identity = tailscaleJson(command, ['status']);
    const dnsName = identity.Self?.DNSName;
    if (typeof dnsName === 'string') {
      const candidate = dnsName.replace(/\.$/, '');
      const label = /^[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?$/i;
      if (candidate.length <= 253 && candidate.split('.').every(part => label.test(part))) hostname = candidate;
    }
  } catch {
    // Serve status can still reveal an occupied port when identity is unavailable.
  }
  try {
    config = tailscaleJson(command, ['serve', 'status']);
  } catch (error) {
    return { hostname, state: 'unavailable', problem: error.message };
  }
  const hostPort = hostname && `${hostname}:${MCP_PORT}`;
  const funnelKeys = portKeys(config.AllowFunnel);
  if ([config, ...Object.values(config.Foreground ?? {})]
    .some(entry => portKeys(entry?.AllowFunnel).some(key => entry.AllowFunnel[key]))) {
    return { hostname, state: 'conflict', problem: `Funnel is enabled on port ${MCP_PORT}` };
  }
  if (Object.values(config.Foreground ?? {}).some(usesPort) ||
      (usesPort(config) && (!hostname ||
        !isDeepStrictEqual(config.TCP?.[MCP_PORT], { HTTPS: true }) ||
        !isDeepStrictEqual(portKeys(config.Web), [hostPort]) ||
        !isDeepStrictEqual(config.Web[hostPort], { Handlers: { '/': { Proxy: MCP_URL } } }) ||
        funnelKeys.some(key => key !== hostPort)))) {
    return { hostname, state: 'conflict', problem: `port ${MCP_PORT} already has a different Serve mapping` };
  }
  if (usesPort(config)) return { hostname, state: 'ready' };
  if (!hostname) return { state: 'unavailable', problem: 'Tailscale node DNS name unavailable' };
  return { hostname, state: 'missing', problem: `HTTPS port ${MCP_PORT} has no Serve mapping` };
}

export function ensureFirecrawlServe(hostname, command = tailscale) {
  const current = inspectFirecrawlServe(command);
  if (current.state === 'conflict' || current.state === 'unavailable') throw new Error(current.problem);
  if (current.hostname !== hostname) throw new Error('Tailscale node DNS name changed during install');
  if (current.state === 'ready') return;
  const result = command(['serve', '--bg', '--https=' + MCP_PORT, MCP_URL]);
  if (result.status !== 0) throw new Error(`tailscale serve failed (${result.error?.code ?? result.status ?? result.signal})`);
  const after = inspectFirecrawlServe(command);
  if (after.state !== 'ready' || after.hostname !== hostname) {
    throw new Error(after.problem ?? 'Tailscale Serve mapping failed readback');
  }
}

function localInstalled(layout) {
  if (!existsSync(layout.local)) return false;
  const result = spawnSync(layout.local, ['--version'], { encoding: 'utf8', timeout: 5000, env: {} });
  return result.status === 0 && result.stdout.trim() === `firecrawl-local ${LOCAL_VERSION}`;
}

function frontInstalled(layout) {
  try {
    const pkg = JSON.parse(read(join(layout.frontRoot, 'node_modules/firecrawl-mcp/package.json')));
    return pkg?.version === FRONT_VERSION && existsSync(layout.front);
  } catch {
    return false;
  }
}

function checkedInstall(command, args, description, options = {}) {
  const result = spawnSync(command, args, { encoding: 'utf8', timeout: 15 * 60_000, ...options });
  if (result.status !== 0) throw new Error(`Firecrawl: ${description} failed (${result.error?.code ?? result.status ?? result.signal})`);
}

function installPackages(layout, home, node, source) {
  checkedInstall(node, ['-e', `
    const [major, minor] = process.versions.node.split('.').map(Number);
    if (major < 22 || (major === 22 && minor < 18)) process.exit(1);
  `], 'Node >= 22.18.0 check', { timeout: 5000, env: {} });
  mkdirSync(layout.root, { recursive: true, mode: 0o700 });
  const toolPath = `${join(home, '.cargo/bin')}:${dirname(node)}:/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin`;
  const installScratch = join(layout.root, 'tmp');
  mkdirSync(installScratch, { mode: 0o700, recursive: true });
  const toolEnv = { HOME: home, PATH: toolPath, TMPDIR: installScratch };
  if (!localInstalled(layout)) {
    checkedInstall('cargo', ['install', 'firecrawl-local', '--version', LOCAL_VERSION, '--locked', '--force', '--root', layout.cargoRoot],
      `cargo install firecrawl-local@${LOCAL_VERSION}`, { env: toolEnv });
    if (!localInstalled(layout)) throw new Error('Firecrawl: unexpected installed crate version');
  }
  if (!frontInstalled(layout)) {
    const stage = mkdtempSync(join(layout.root, 'mcp-stage-'));
    try {
      for (const name of ['package.json', 'package-lock.json']) {
        copyFileSync(join(source, 'scripts/hooks/firecrawl-mcp', name), join(stage, name));
      }
      checkedInstall('npm', ['ci', '--prefix', stage, '--ignore-scripts', '--no-audit', '--no-fund',
        '--userconfig', '/dev/null', '--globalconfig', join(stage, 'npm-global.conf'), '--registry', 'https://registry.npmjs.org'],
      `npm ci firecrawl-mcp@${FRONT_VERSION}`, { cwd: stage, env: toolEnv });
      if (!frontInstalled({ frontRoot: stage, front: join(stage, 'node_modules/firecrawl-mcp/dist/index.js') })) {
        throw new Error('Firecrawl: unexpected installed MCP package version');
      }
      // An invalid package is moved aside only on repair. Keep it for diagnosis.
      if (existsSync(layout.frontRoot)) renameSync(layout.frontRoot, layout.frontRoot + '.previous-' + randomUUID());
      renameSync(stage, layout.frontRoot);
    } finally {
      rmSync(stage, { recursive: true, force: true });
    }
  }
}

function loadedState(command, service) {
  try {
    const result = command(['print', service]);
    return /^\s*state = running\s*$/m.test(result) ? 'running' : 'stopped';
  } catch (error) {
    if (error.code === 'LAUNCHD_NOT_LOADED') return 'missing';
    throw error;
  }
}

function ready(url) {
  const result = spawnSync('/usr/bin/curl', ['--noproxy', '*', '-fsS', '--max-time', '1', '--output', '/dev/null', url],
    { env: {}, timeout: 1500 });
  return result.status === 0;
}

// Check both local listeners after hook publication, independent of Serve or config drift.
export function firecrawlDown(home) {
  if (!actualHome(home)) return false;
  const deadline = Date.now() + 15_000;
  for (;;) {
    if (ready(API_URL + '/health') && ready(MCP_URL + '/ready')) return false;
    if (Date.now() + 2000 >= deadline) return true;
    Atomics.wait(new Int32Array(new SharedArrayBuffer(4)), 0, 0, 2000);
  }
}

// An already-current install only reconciles links. Check readiness without
// reapplying hooks or changing a service.
if (process.argv[1] && pathToFileURL(process.argv[1]).href === import.meta.url) {
  const manifest = JSON.parse(readFileSync(new URL('./manifest.json', import.meta.url)));
  if (managesFirecrawl(manifest, 'client') && firecrawlDown(homedir())) process.exitCode = 78;
}

export function reportFirecrawlStatus({ home = homedir(), node = stableNode(), command = launchctl, probe = ready,
  activate = actualHome(home), tailscaleCommand = tailscale } = {}) {
  const tailnet = activate ? inspectFirecrawlServe(tailscaleCommand) : { state: 'unavailable', problem: 'synthetic home' };
  const layout = firecrawlLayout(home, node, tailnet.hostname);
  const installed = [localInstalled(layout), frontInstalled(layout), existsSync(layout.jobs[2].args.at(-1))];
  let drift = 0;
  for (const [index, job] of layout.jobs.entries()) {
    let reason;
    if (read(job.path) !== job.text) reason = 'launch agent missing or changed';
    else if (!installed[index]) reason = 'pinned package missing or changed';
    else {
      try {
        const state = activate ? loadedState(command, launchDomain() + '/' + job.label) : 'missing';
        if (job.interval ? state === 'missing' : state !== 'running' || !probe(job.readiness)) {
          reason = 'service down';
        }
      } catch {
        reason = 'launchd state unavailable';
      }
    }
    if (reason) {
      console.log(`${job.name} drift: ${reason}`);
      drift++;
    } else console.log(`${job.name} ok`);
  }
  if (tailnet.state !== 'ready') {
    console.log(`firecrawl-tailnet drift: ${tailnet.problem}`);
    drift++;
  } else console.log('firecrawl-tailnet ok');
  return drift;
}

export function prepareFirecrawlConfig(plan, source, { home = homedir(), node = stableNode(), tailscaleCommand = tailscale } = {}) {
  if (!plan?.firecrawl) return plan;
  const skipMigration = reason => {
    console.error(`${reason}; Codex config migration skipped`);
    return { ...plan, configNext: plan.configWithoutFirecrawl, firecrawl: undefined };
  };
  const activate = actualHome(home);
  const tailnet = activate ? inspectFirecrawlServe(tailscaleCommand) : null;
  // Leave the existing mapping and Firecrawl services alone while hooks proceed.
  if (tailnet?.state === 'conflict') return skipMigration(`firecrawl-tailnet drift: ${tailnet.problem}`);
  try {
    if (plan.firecrawl === 'conflict') throw new Error('cannot safely migrate the Codex entry');
    if (activate) installFirecrawlServices(source, home, node, tailnet.hostname);
  } catch (error) {
    const skipped = skipMigration(`firecrawl drift: ${error.message}`);
    if (error.departureUnconfirmed) skipped.departureUnconfirmed = true;
    return skipped;
  }
  if (activate) {
    try {
      if (tailnet.state === 'unavailable') throw new Error(tailnet.problem);
      ensureFirecrawlServe(tailnet.hostname, tailscaleCommand);
    } catch (error) {
      console.error(`firecrawl-tailnet drift: ${error.message}`);
    }
  }
  return plan;
}

function installFirecrawlServices(source, home, node, tailnetName) {
  const layout = firecrawlLayout(home, node, tailnetName);
  installPackages(layout, home, node, source);
  mkdirSync(layout.runtimeHome, { mode: 0o700, recursive: true });
  mkdirSync(layout.logs, { mode: 0o700, recursive: true });
  mkdirSync(join(home, 'Library/LaunchAgents'), { recursive: true });
  // A SQLite write reservation is shared with the Python watcher. No rows
  // are needed and process exit releases the lock, even after a crash.
  const { DatabaseSync } = process.getBuiltinModule('node:sqlite');
  const lock = new DatabaseSync(join(layout.root, 'switch.db'));
  try {
    lock.exec('PRAGMA busy_timeout=150000; BEGIN IMMEDIATE');
    switchServices(layout);
  } finally {
    lock.close();
  }
}

function switchServices(layout) {
  const replacements = layout.jobs.filter(job => job.readiness).map(job => switchJob(layout, job));
  // The API may have stopped while the front was starting.
  const [api] = layout.jobs;
  try {
    if (loadedState(launchctl, launchDomain() + '/' + api.label) !== 'running' || !ready(api.readiness)) {
      throw new Error('Firecrawl: API unavailable after front startup');
    }
  } catch (error) {
    replacements[0]?.restore(error);
    throw error;
  }
  for (const replacement of replacements) {
    if (replacement) pruneVersions(layout.root, replacement);
  }
  try { switchJob(layout, layout.jobs[2]); }
  catch (error) { console.error(`firecrawl-watch drift: ${error.message}`); }
}

function removePackage(directory) {
  for (const name of readdirSync(directory)) {
    const path = join(directory, name);
    if (lstatSync(path).isDirectory()) removePackage(path);
    else unlinkSync(path);
  }
  rmdirSync(directory);
}

function pruneVersions(root, { prefix, old, current }) {
  try {
    if (!lstatSync(dirname(root)).isDirectory() || !lstatSync(root).isDirectory()) return;
    for (const name of readdirSync(root)) {
      if (!name.startsWith(prefix) || !/^(?:mcp|local)-\d+\.\d+\.\d+$/.test(name)) continue;
      const path = join(root, name);
      if (path === old || path === current) continue;
      try {
        if (lstatSync(path).isDirectory()) removePackage(path);
      } catch (error) {
        console.error(`Firecrawl: could not remove ${name} (${error.code})`);
      }
    }
  } catch (error) {
    console.error(`Firecrawl: could not list old packages (${error.code})`);
  }
}

function writeJob(path, text) {
  const stage = path + '.new-' + randomUUID();
  try {
    writeFileSync(stage, text, { flag: 'wx', mode: 0o600 });
    renameSync(stage, path);
  } finally {
    rmSync(stage, { force: true });
  }
}

function waitForJob(service, job) {
  if (job.interval) {
    if (loadedState(launchctl, service) === 'missing') throw new Error(job.name + ' not loaded');
    return;
  }
  const deadline = Date.now() + 10_000;
  do {
    if (loadedState(launchctl, service) === 'running' && ready(job.readiness)) return;
    Atomics.wait(new Int32Array(new SharedArrayBuffer(4)), 0, 0, 250);
  } while (Date.now() < deadline);
  throw new Error(`${job.name} did not become ready`);
}

function switchJob(layout, job) {
  const domain = launchDomain();
  const service = domain + '/' + job.label;
  const loaded = loadedState(launchctl, service);
  const previous = read(job.path);
  if (loaded !== 'missing' && previous === job.text) return waitForJob(service, job);

  const front = job.name === 'firecrawl-mcp';
  const current = front ? layout.frontRoot : layout.cargoRoot;
  const entry = front ? layout.front : layout.local;
  const prefix = front ? 'mcp-' : 'local-';
  const start = '<string>' + xml(join(layout.root, prefix));
  const version = previous?.split(start)[1]?.split('/')[0];
  const old = version && /^\d+\.\d+\.\d+$/.test(version) ? join(layout.root, prefix + version) : null;
  const oldEntry = old && old + entry.slice(current.length);
  const changed = old && old !== current && previous.includes('<string>' + xml(oldEntry) + '</string>');

  if (loaded !== 'missing') unloadJob(launchctl, service);
  try {
    writeJob(job.path, job.text);
    loadJob(launchctl, domain, job.path, service);
    waitForJob(service, job);
  } catch (error) {
    if (changed) restore(error);
    throw error;
  }
  if (changed) return { prefix, old, current, restore };

  function restore(error) {
    const failure = `Firecrawl: ${prefix}${front ? FRONT_VERSION : LOCAL_VERSION} failed (${error.message})`;
    try {
      if (!existsSync(oldEntry)) throw new Error('previous executable missing');
      if (loadedState(launchctl, service) !== 'missing') unloadJob(launchctl, service);
      writeJob(job.path, previous);
      loadJob(launchctl, domain, job.path, service);
      waitForJob(service, job);
    } catch (rollback) {
      // Keep both failures visible even if a final load of the installed plist works.
      try {
        if (loadedState(launchctl, service) === 'missing') loadJob(launchctl, domain, job.path, service);
        else if (rollback.departureUnconfirmed) throw rollback;
      } catch (last) {
        throw Object.assign(new Error(`${failure}; could not restore ${prefix}${version}: ${rollback.message}; final load: ${last.message}`),
          { departureUnconfirmed: rollback.departureUnconfirmed });
      }
      throw new Error(`${failure}; could not restore ${prefix}${version}: ${rollback.message}`);
    }
    throw new Error(`${failure}; restored ${prefix}${version}`);
  }
}
