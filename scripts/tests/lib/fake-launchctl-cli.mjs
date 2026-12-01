// Scripted launchctl for installer tests (see fake-launchctl.mjs). In FAKE_LAUNCHCTL_DIR:
//   calls.log  one line per call
//   loaded     present while the job is loaded (holds the bootstrapped plist path)
//   dump.txt   what `print` writes for a loaded job
// FAKE_BOOTSTRAP_ONLY_IF=<text>: bootstrap fails unless the plist contains <text>.
import { appendFileSync, existsSync, readFileSync, rmSync, writeFileSync } from 'node:fs';
import path from 'node:path';

const dir = process.env.FAKE_LAUNCHCTL_DIR;
if (!dir) { console.error('fake launchctl: FAKE_LAUNCHCTL_DIR required'); process.exit(2); }
const [cmd, ...rest] = process.argv.slice(2);
appendFileSync(path.join(dir, 'calls.log'), `${[cmd, ...rest].join(' ')}\n`);
const loaded = path.join(dir, 'loaded');
switch (cmd) {
  case 'print':
    if (!existsSync(loaded)) { console.error(`Could not find service "${rest[0]}" in domain for user gui: 501`); process.exit(113); }
    process.stdout.write(readFileSync(path.join(dir, 'dump.txt'), 'utf8'));
    break;
  case 'bootout':
    rmSync(loaded, { force: true });
    break;
  case 'enable':
    break;
  case 'bootstrap': {
    const marker = process.env.FAKE_BOOTSTRAP_ONLY_IF;
    if (marker && !readFileSync(rest[1], 'utf8').includes(marker)) { console.error('Bootstrap failed: 5: Input/output error'); process.exit(5); }
    writeFileSync(loaded, rest[1]);
    break;
  }
  default:
    console.error(`fake launchctl: unsupported ${cmd}`);
    process.exit(64);
}
