import { strict as assert } from 'node:assert';
import { mkdtempSync, mkdirSync, rmSync, writeFileSync } from 'node:fs';
import { dirname, join } from 'node:path';
import { fileURLToPath } from 'node:url';
import test from 'node:test';
import { firecrawlLayout, reportFirecrawlStatus } from './firecrawl-services.mjs';

test('the front plist uses the stable Homebrew Node path for an existing keg', t => {
  const scratch = fileURLToPath(new URL('../../docs.local/firecrawl-status/', import.meta.url));
  mkdirSync(scratch, { recursive: true });
  const home = mkdtempSync(join(scratch, 'keg-'));
  t.after(() => rmSync(home, { recursive: true, force: true }));
  const keg = join(home, 'Cellar/node/26.14.0/bin/node'), opt = join(home, 'opt/node/bin/node');
  for (const binary of [keg, opt]) {
    mkdirSync(dirname(binary), { recursive: true });
    writeFileSync(binary, '#!/bin/sh\nexit 0\n', { mode: 0o700 });
  }
  const plist = firecrawlLayout(home, keg).jobs[1].text;
  assert.ok(plist.includes('<string>' + opt + '</string>'));
  assert.ok(!plist.includes(keg));
});

test('status detects each stopped Firecrawl service independently', t => {
  const scratch = fileURLToPath(new URL('../../docs.local/firecrawl-status/', import.meta.url));
  mkdirSync(scratch, { recursive: true });
  const home = mkdtempSync(join(scratch, 'home-'));
  t.after(() => rmSync(home, { recursive: true, force: true }));
  const node = process.execPath;
  const layout = firecrawlLayout(home, node);
  for (const job of layout.jobs) {
    mkdirSync(dirname(job.path), { recursive: true });
    writeFileSync(job.path, job.text);
  }
  mkdirSync(dirname(layout.local), { recursive: true });
  writeFileSync(layout.local, '#!/bin/sh\nprintf "%s\\n" "firecrawl-local 0.1.0"\n', { mode: 0o700 });
  mkdirSync(dirname(layout.front), { recursive: true });
  writeFileSync(layout.front, '');
  writeFileSync(join(dirname(layout.front), '../package.json'), '{"version":"3.42.0"}');

  const messages = [];
  t.mock.method(console, 'log', message => messages.push(message));
  for (const stopped of layout.jobs) {
    messages.length = 0;
    const command = ([, service]) => service.endsWith(stopped.label) ? '\tstate = waiting\n' : '\tstate = running\n';
    assert.equal(reportFirecrawlStatus({ home, node, activate: true, command, probe: () => true }), 1);
    assert.ok(messages.includes(stopped.name + ' drift: service down'));
    const healthy = layout.jobs.find(job => job !== stopped);
    assert.ok(messages.includes(healthy.name + ' ok'));
  }
  assert.equal(reportFirecrawlStatus({ home, node, activate: true,
    command: () => '\tstate = running\n', probe: () => true }), 0);
});
