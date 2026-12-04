import { spawnSync } from 'node:child_process';
import { randomUUID } from 'node:crypto';
import { copyFileSync, existsSync, mkdirSync, mkdtempSync, readFileSync, realpathSync, renameSync, rmSync, writeFileSync } from 'node:fs';
import { homedir, userInfo } from 'node:os';
import { dirname, join } from 'node:path';
import { launchctl, xml } from './fleet-jobs.mjs';
import { machineHost } from './machine-host.mjs';

// Legacy releases and standalone hook fixtures can omit boundary tooling.
const boundaryModule = new URL('../ci/boundary-clones.mjs', import.meta.url);
const { stableNodePath = node => node } = existsSync(boundaryModule) ? await import(boundaryModule) : {};

const LOCAL_VERSION = '0.1.0';
const FRONT_VERSION = '3.42.0';
const HOST = '127.0.0.1';
const API_PORT = '3912';
const MCP_PORT = '3913';
const API_URL = `http://${HOST}:${API_PORT}`;
const MCP_URL = `http://${HOST}:${MCP_PORT}`;

export function managesFirecrawl(manifest, profile) {
  if (!manifest.firecrawl_hosts?.length) return false;
  const host = machineHost();
  return manifest.firecrawl_hosts.includes(host) && host === (profile === 'client' ? 'm1' : profile);
}

export function firecrawlLayout(home, node) {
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
        'FIRECRAWL_NO_SEARCH_FEEDBACK=true', 'FIRECRAWL_NO_ENDPOINT_FEEDBACK=true', 'FIRECRAWL_MCP_LIBRARY_SKILLS=false', stableNodePath(node), front] },
  ].map(job => {
    const label = 'com.golems.' + job.name;
    const args = ['/usr/bin/env', '-i', `HOME=${runtimeHome}`, 'PATH=/usr/bin:/bin', ...job.args];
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
  <key>RunAtLoad</key><true/>
  <key>KeepAlive</key><true/>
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
  checkedInstall(node, ['-e', 'if (Number(process.versions.node.split(".")[0]) < 22) process.exit(1)'],
    'Node >= 22 check', { timeout: 5000, env: {} });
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

export function reportFirecrawlStatus({ home = homedir(), node = stableNode(), command = launchctl, probe = ready,
  activate = actualHome(home) } = {}) {
  const layout = firecrawlLayout(home, node);
  const installed = [localInstalled(layout), frontInstalled(layout)];
  let drift = 0;
  for (const [index, job] of layout.jobs.entries()) {
    let reason;
    if (read(job.path) !== job.text) reason = 'launch agent missing or changed';
    else if (!installed[index]) reason = 'pinned package missing or changed';
    else {
      try {
        if (!activate || loadedState(command, launchDomain() + '/' + job.label) !== 'running' || !probe(job.readiness)) {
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
  return drift;
}

export function prepareFirecrawlConfig(plan, source, options) {
  if (!plan?.firecrawl) return plan;
  try {
    if (plan.firecrawl === 'conflict') throw new Error('cannot safely migrate the Codex entry');
    installFirecrawlServices(source, options);
    return plan;
  } catch (error) {
    console.error(`firecrawl drift: ${error.message}; Codex config migration skipped`);
    return { ...plan, configNext: plan.configWithoutFirecrawl, firecrawl: undefined };
  }
}

function installFirecrawlServices(source, { home = homedir(), node = stableNode() } = {}) {
  // A synthetic HOME must never write packages or activate jobs in the real GUI domain.
  if (!actualHome(home)) return;
  const layout = firecrawlLayout(home, node);
  installPackages(layout, home, node, source);
  mkdirSync(layout.runtimeHome, { mode: 0o700, recursive: true });
  mkdirSync(layout.logs, { mode: 0o700, recursive: true });
  mkdirSync(join(home, 'Library/LaunchAgents'), { recursive: true });
  const domain = launchDomain();
  for (const job of layout.jobs) {
    const service = domain + '/' + job.label;
    const loaded = loadedState(launchctl, service);
    if (loaded !== 'missing' && read(job.path) === job.text) continue;
    if (loaded !== 'missing') launchctl(['bootout', service]);
    const stage = job.path + '.new-' + randomUUID();
    try {
      writeFileSync(stage, job.text, { flag: 'wx', mode: 0o600 });
      renameSync(stage, job.path);
    } finally {
      rmSync(stage, { force: true });
    }
    launchctl(['bootstrap', domain, job.path]);
  }
  const deadline = Date.now() + 10_000;
  do {
    if (layout.jobs.every(job => loadedState(launchctl, domain + '/' + job.label) === 'running' && ready(job.readiness))) return;
    Atomics.wait(new Int32Array(new SharedArrayBuffer(4)), 0, 0, 250);
  } while (Date.now() < deadline);
  throw new Error('Firecrawl: pinned loopback services did not become ready; Codex config migration was not applied');
}
