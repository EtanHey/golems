import { realNode } from './lib/node-home.mjs';
import { test, expect } from 'bun:test';
import { spawnSync } from 'node:child_process';
import { existsSync, readdirSync, statSync, mkdtempSync, mkdirSync, readFileSync, writeFileSync, rmSync } from 'node:fs';
import { join, resolve } from 'node:path';
import { installWrapper } from '../../launchd/named-program.mjs';
const root = resolve(import.meta.dir, '../..');
const scratchRoot = join(root, 'docs.local/w171/round2');
mkdirSync(scratchRoot, { recursive: true });

function fixture(label = 'com.golems.stream-watcher', policy = '<key>KeepAlive</key><true/>') {
  const home = mkdtempSync(join(scratchRoot, 'transaction-'));
  const bin = join(home, 'bin'); mkdirSync(bin);
  const agents = join(home, 'Library/LaunchAgents'); mkdirSync(agents, { recursive: true });
  const plist = join(agents, label + '.plist');
  const oldWrapper = join(home, 'previous-wrapper'); writeFileSync(oldWrapper, '#!/bin/sh\nexit 0\n', { mode: 0o755 });
  const old = `<?xml version="1.0"?><plist version="1.0"><dict><key>Label</key><string>${label}</string><key>ProgramArguments</key><array><string>${oldWrapper}</string></array>${policy}<!-- OLD-DEFINITION --></dict></plist>\n`;
  writeFileSync(plist, old); writeFileSync(join(home, 'state'), 'loaded');
  writeFileSync(join(bin, 'launchctl'), `#!/bin/bash
printf '%s\\n' "$*" >> "$HOME/calls"
state=$(cat "$HOME/state")
case "$1" in
  print)
    case "$state" in
      loaded)
        busy=0
        if [[ -f "$HOME/busy" ]]; then busy=$(cat "$HOME/busy"); fi
        echo "$2 = {"
        if [[ "$TRIGGERS" == 1 ]]; then
          echo "  event triggers = {"
          echo "    timer => {"
          echo "      program = hidden"
          echo "    }"
          echo "  }"
        fi
        if (( busy > 0 )); then
          echo "  state = running"
          echo "$((busy - 1))" > "$HOME/busy"
        else
          echo "  state = not running"
        fi
        echo "  program = /fixture/job with spaces"
        echo "  last exit code = 7"
        echo "  environment = {"
        echo "    program = hidden"
        echo "    VARIABLE => hidden"
        echo "  }"
        echo "  pid = 999"
        echo "}"
        exit 0 ;;
      0) exit 1 ;;
      *) echo "$((state - 1))" > "$HOME/state"; exit 0 ;;
    esac ;;
  bootout) echo "$LINGER" > "$HOME/state" ;;
  bootstrap)
    if [[ "$state" != 0 ]]; then echo 'still loaded' >&2; exit 5; fi
    if /usr/bin/grep -q OLD-DEFINITION "$3"; then
      echo bootstrap-old >> "$HOME/calls"
    else
      echo bootstrap-new >> "$HOME/calls"
      if [[ "$FAIL_NEW" == 1 ]]; then
        echo loaded > "$HOME/state"
        echo 999 > "$HOME/busy"
        exit 5
      fi
    fi
    echo loaded > "$HOME/state" ;;
  *) exit 99 ;;
esac
`, { mode: 0o755 });
  // Deterministic poll transitions; no wall-clock sleeps in the fixture.
  writeFileSync(join(bin, 'sleep'), '#!/bin/sh\necho "sleep $1" >> "$HOME/waits"\n', { mode: 0o755 });
  return { home, bin, plist, old, oldWrapper };
}
const timed = 'com.golems.marketplace-gc';
for (const policy of ['<true/>', '<dict><key>SuccessfulExit</key><false/></dict>', 'unreadable']) {
  test(`replace a running service without waiting (${policy})`, () => {
    const f = fixture(timed, '<key>KeepAlive</key>' + policy);
    try {
      if (policy === 'unreadable') writeFileSync(f.plist, 'invalid plist!');
      writeFileSync(join(f.home, 'busy'), '999');
      const r = Bun.spawnSync(['bash', join(root, 'launchd/install-job.sh'), timed], {
        env: { HOME: f.home, PATH: `${f.bin}:${process.env.PATH}`, NODE_BIN: realNode, LINGER: '0' },
        stdout: 'pipe', stderr: 'pipe',
      });
      expect(r.exitCode, r.stderr.toString()).toBe(0);
      expect(existsSync(join(f.home, 'waits'))).toBe(false);
      expect(readFileSync(join(f.home, 'calls'), 'utf8')).toContain('bootstrap-new');
    } finally { rmSync(f.home, { recursive: true, force: true }); }
  });
}
for (const busy of [2, 121]) {
  test(`busy job waits for completion or stops before unload (${busy})`, () => {
    const f = fixture(timed, '<key>StartInterval</key><integer>60</integer>' +
      (busy === 2 ? '<key>KeepAlive</key><false/>' : ''));
    try {
      writeFileSync(join(f.home, 'busy'), String(busy));
      const r = Bun.spawnSync(['bash', join(root, 'launchd/install-job.sh'), timed], {
        env: { HOME: f.home, PATH: `${f.bin}:${process.env.PATH}`, NODE_BIN: realNode, LINGER: '0', TRIGGERS: '1' },
        stdout: 'pipe', stderr: 'pipe',
      });
      const calls = readFileSync(join(f.home, 'calls'), 'utf8');
      expect(readFileSync(join(f.home, 'waits'), 'utf8')).toBe('sleep 1\n'.repeat(Math.min(busy, 120)));
      if (busy > 120) {
        expect(r.exitCode).toBe(1);
        expect(r.stderr.toString().split('\n').filter(line => line.startsWith('ERROR:')))
          .toEqual([expect.stringContaining(`ERROR: ${timed} still running after 120 seconds, leaving it loaded. Retained ${f.plist}.candidate and ${f.plist}.prev.`)]);
        expect(calls).not.toMatch(/bootout|bootstrap/);
        expect(readFileSync(f.plist, 'utf8')).toBe(f.old);
        expect(readFileSync(join(f.home, 'state'), 'utf8')).toBe('loaded');
      } else {
        expect(r.exitCode, r.stderr.toString()).toBe(0);
        expect(calls).toContain('bootstrap-new');
        const output = r.stdout.toString();
        for (const field of ['label = ' + timed, 'state = not running',
          'last exit code = 7', 'program = /fixture/job with spaces']) expect(output).toContain(field);
        expect(output + r.stderr.toString()).not.toMatch(/hidden|environment =|pid =/);
      }
    } finally { rmSync(f.home, { recursive: true, force: true }); }
  });
}

for (const [label, policy] of [
  ['com.golems.comfyui', '<key>KeepAlive</key><false/>'],
  ['com.golems.stream-watcher', ''],
]) {
  test(`untimed service skips the finite wait for ${label}`, () => {
    const f = fixture(label, policy);
    try {
      writeFileSync(join(f.home, 'busy'), '121');
      const r = Bun.spawnSync(['bash', join(root, 'launchd/install-job.sh'), label], {
        env: { HOME: f.home, PATH: `${f.bin}:${process.env.PATH}`, NODE_BIN: realNode, LINGER: '0' },
        stdout: 'pipe', stderr: 'pipe',
      });
      expect(existsSync(join(f.home, 'waits')), 'waited for a long-running service').toBe(false);
      expect(r.exitCode, r.stderr.toString()).toBe(0);
      expect(readFileSync(join(f.home, 'calls'), 'utf8')).toContain('bootstrap-new');
      expect(readFileSync(join(f.home, 'state'), 'utf8').trim()).toBe('loaded');
    } finally { rmSync(f.home, { recursive: true, force: true }); }
  }, 30000);
}

test('an unfamiliar server without a timer is replaced immediately', () => {
  const label = 'com.example.future-server';
  const f = fixture(label, '<key>RunAtLoad</key><true/>');
  try {
    writeFileSync(join(f.home, 'busy'), '1');
    writeFileSync(f.plist + '.candidate', f.old.replace('OLD-DEFINITION', 'NEW-DEFINITION'));
    const script = 'set -euo pipefail; source "$1"; domain=fixture; lock_install "$2"; activate_candidate "$2" "$3"';
    const r = Bun.spawnSync(['bash', '-c', script, 'test', join(root, 'launchd/unload-label.sh'), label, f.plist], {
      env: { HOME: f.home, PATH: `${f.bin}:${process.env.PATH}`, NODE_BIN: realNode, LINGER: '0' },
    });
    expect(r.exitCode, r.stderr.toString()).toBe(0);
    expect(existsSync(join(f.home, 'waits')), 'waited for an untimed server with an unfamiliar label').toBe(false);
    expect(readFileSync(join(f.home, 'calls'), 'utf8')).toContain('bootstrap-new');
  } finally { rmSync(f.home, { recursive: true, force: true }); }
});

test('a service label still waits for an installed calendar job', () => {
  const label = 'com.golems.stream-watcher';
  const f = fixture(label, '<key>StartCalendarInterval</key><dict><key>Hour</key><integer>8</integer></dict>');
  try {
    writeFileSync(join(f.home, 'busy'), '1');
    const r = Bun.spawnSync(['bash', join(root, 'launchd/install-job.sh'), label], {
      env: { HOME: f.home, PATH: `${f.bin}:${process.env.PATH}`, NODE_BIN: realNode, LINGER: '0' },
      stdout: 'pipe', stderr: 'pipe',
    });
    expect(r.exitCode, r.stderr.toString()).toBe(0);
    expect(readFileSync(join(f.home, 'waits'), 'utf8')).toBe('sleep 1\n');
  } finally { rmSync(f.home, { recursive: true, force: true }); }
});

for (const existing of [true, false]) {
  test(`failed install reports that an unloaded job stays unloaded (existing plist: ${existing})`, () => {
    const f = fixture();
    try {
      writeFileSync(join(f.home, 'state'), '0');
      if (!existing) rmSync(f.plist);
      const r = Bun.spawnSync(['bash', join(root, 'launchd/install-job.sh'), 'com.golems.stream-watcher'], {
        env: { HOME: f.home, PATH: `${f.bin}:${process.env.PATH}`, NODE_BIN: realNode, LINGER: '0', FAIL_NEW: '1' },
      });
      expect(r.exitCode).toBe(1);
      expect(readFileSync(join(f.home, 'state'), 'utf8').trim()).toBe('0');
      expect(readFileSync(join(f.home, 'calls'), 'utf8')).not.toContain('bootstrap-old');
      if (existing) expect(readFileSync(f.plist, 'utf8')).toBe(f.old);
      else expect(existsSync(f.plist)).toBe(false);
      expect(r.stderr.toString(), 'missing unloaded outcome').toContain('com.golems.stream-watcher was not loaded and stays unloaded');
    } finally { rmSync(f.home, { recursive: true, force: true }); }
  });
}

for (const fail of [false, true]) {
  test(`job reload waits for departure and ${fail ? 'restores old job on bootstrap failure' : 'bootstraps once'}`, () => {
    const f = fixture();
    try {
      const r = Bun.spawnSync(['bash', join(root, 'launchd/install-job.sh'), 'com.golems.stream-watcher'], {
        env: { HOME: f.home, PATH: `${f.bin}:${process.env.PATH}`, NODE_BIN: realNode, LINGER: '3', FAIL_NEW: fail ? '1' : '0' }, stdout: 'pipe', stderr: 'pipe',
      });
      const calls = readFileSync(join(f.home, 'calls'), 'utf8');
      if (fail) {
        expect(r.exitCode).not.toBe(0);
        expect(readFileSync(f.plist, 'utf8')).toBe(f.old);
        expect(calls).toContain('bootstrap-old');
        expect(readFileSync(join(f.home, 'waits'), 'utf8')).not.toContain('sleep 1');
        const backups = readdirSync(join(f.home, 'Library/LaunchAgents')).filter(x => x.includes('.prev.'));
        expect(backups).toHaveLength(1);
        expect(readFileSync(join(f.home, 'Library/LaunchAgents', backups[0]), 'utf8')).toBe(f.old);
      } else {
        expect(r.exitCode, r.stderr.toString()).toBe(0);
        expect(calls.split('\n').filter(x => x === 'bootstrap-new')).toHaveLength(1);
        expect(readdirSync(join(f.home, 'Library/LaunchAgents')).filter(x => x.includes('.prev.'))).toHaveLength(0);
      }
      expect(readFileSync(join(f.home, 'state'), 'utf8').trim()).toBe('loaded');
      expect(readFileSync(f.oldWrapper, 'utf8')).toBe('#!/bin/sh\nexit 0\n');
      const afterBootout = calls.split('\n').slice(calls.split('\n').findIndex(x => x.startsWith('bootout ')) + 1);
      expect(afterBootout.slice(0, 4).every(x => x.startsWith('print '))).toBe(true);
    } finally { rmSync(f.home, { recursive: true, force: true }); }
  });
}

test('process death during wrapper write never publishes a partial executable', () => {
  const home = mkdtempSync(join(scratchRoot, 'crash-'));
  try {
    const source = `
      import fs from 'node:fs';
      import { syncBuiltinESMExports } from 'node:module';
      const write = fs.writeFileSync;
      fs.writeFileSync = (fd, bytes, ...options) => {
        if (typeof fd !== 'number') return write(fd, bytes, ...options);
        write(fd, bytes.slice(0, 7));
        process.kill(process.pid, 'SIGKILL');
      };
      syncBuiltinESMExports();
      const { installWrapper } = await import(${JSON.stringify(join(root, 'launchd/named-program.mjs'))});
      installWrapper(${JSON.stringify(home)}, 'Golems Stream Watcher', '/bin/sh');
    `;
    const r = spawnSync(Bun.which('node'), ['--input-type=module', '-e', source]);
    expect(r.signal).toBe('SIGKILL');
    expect(existsSync(join(home, '.local/lib/golems/Golems Stream Watcher'))).toBe(false);
    const directory = join(home, '.local/lib/golems');
    const stages = readdirSync(directory).filter(x => x.startsWith('.install-'));
    expect(stages).toHaveLength(1);
    expect(statSync(join(directory, stages[0])).mode & 0o777).toBe(0o600);
    const wrapper = installWrapper(home, 'Golems Stream Watcher', '/bin/sh');
    expect(readFileSync(wrapper, 'utf8')).toBe(`#!/bin/sh\nset -eu\nexec '/bin/sh' "$@"\n`);
  } finally { rmSync(home, { recursive: true, force: true }); }
});
