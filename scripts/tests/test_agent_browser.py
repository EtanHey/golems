import json
import os
from pathlib import Path
import subprocess
import tempfile
import time
import unittest
from unittest import mock
import runpy
import signal
import sys

ROOT = Path(__file__).resolve().parents[2]
SCRIPT = ROOT / 'scripts/agent-browser/agent-browser'


class AgentBrowserTests(unittest.TestCase):
    def setUp(self):
        scratch = ROOT / '.worktrees/agent-browser-tests'
        scratch.mkdir(parents=True, exist_ok=True)
        self.temp = tempfile.TemporaryDirectory(dir=scratch)
        self.addCleanup(self.temp.cleanup)
        self.home = Path(self.temp.name)
        self.bin = self.home / 'bin'
        self.bin.mkdir()
        self.profile = self.home / 'Library/Application Support/golems-agent-browser'
        self.clones = self.home / 'X/com.google.Chrome.beta.code_sign_clone'
        self.env = dict(os.environ, HOME=str(self.home), PATH=f'{self.bin}:{os.environ["PATH"]}')
        # The launcher derives the clone folder from getconf; the stub keeps every test inside this temp home.
        self.stub('getconf', 'from pathlib import Path\nimport sys\np=Path.home()\nif (p/"getconf_fail").exists():sys.exit(1)\nprint("relative/T/" if (p/"getconf_relative").exists() else str(p/("Q" if (p/"getconf_not_t").exists() else "T"))+"/")')
        self.stub('open','import json,sys\nfrom pathlib import Path\np=Path.home()\n(p/"argv").write_text(json.dumps(sys.argv[1:]))\n(p/"running").touch()')
        self.stub('lsof', 'from pathlib import Path\nimport sys\np=Path.home()\nif "+D" in sys.argv:\n    name=Path(sys.argv[-1]).name\n    if (p/"lsof_broken").exists():sys.exit(2)\n    if (p/"lsof_slow").exists():import time;time.sleep(2)\n    if (p/"lsof_warning").exists():print("lsof: WARNING: cannot stat() directory",file=sys.stderr);sys.exit(1)\n    if name.startswith("code_sign_clone.Gone"):import shutil;shutil.rmtree(sys.argv[-1])\n    if (p/("held-"+name)).exists():print("p777\\nn"+sys.argv[-1]);sys.exit(0)\n    sys.exit(1)\nif not (p/"running").exists():sys.exit(1)\nprint("p12345\\nn" + ("*:9333" if (p/"unsafe").exists() else "127.0.0.1:9333"))')
        self.stub('ps', 'from pathlib import Path\nimport sys\np=Path.home()\nif (p/"late_beta").exists():\n    c=p/"ps_calls";n=int(c.read_text()) if c.exists() else 0;c.write_text(str(n+1))\n    if n>=1:print("4242 /Applications/Google Chrome Beta.app/Contents/MacOS/Google Chrome Beta --user-data-dir=/another-profile");sys.exit(0)\nif not (p/"running").exists() and not (p/"starting").exists() and not (p/"other_profile").exists():sys.exit(0)\ncommand="/Applications/Google Chrome Beta.app/Contents/MacOS/Google Chrome Beta --user-data-dir=" + str(p/"Library/Application Support/golems-agent-browser") + " --remote-debugging-port=9333" if not (p/"foreign").exists() else "unrelated browser"\nif (p/"other_profile").exists():command="/Applications/Google Chrome Beta.app/Contents/MacOS/Google Chrome Beta --user-data-dir=/another-profile"\nprint(("12345 " if "-axo" in sys.argv else "") + command)')

    def stub(self, name, body):
        target = self.bin / name
        target.write_text('#!/usr/bin/env python3\n' + body + '\n')
        target.chmod(0o755)

    def run_cli(self, *arguments, python='python3'):
        # Never signal a real process from a fake-pid fixture, including reaping.
        runner = """
import os, runpy, sys
from pathlib import Path
from unittest import mock
def terminate(pid, sig):
    home = Path.home()
    with (home / 'signals').open('a') as log:
        log.write(f'{pid} {int(sig)}\\n')
    for marker in ('running', 'starting'):
        (home / marker).unlink(missing_ok=True)
sys.argv = sys.argv[1:]
if (Path.home() / 'fail-inventory').exists():
    listdir = os.listdir
    def inventory(path='.'):
        if isinstance(path, int) and os.path.samestat(os.fstat(path), (Path.home() / 'X/com.google.Chrome.beta.code_sign_clone').stat()):
            (Path.home() / 'inventory-failed').touch()
            raise OSError(5, 'Input/output error')
        return listdir(path)
    os.listdir = inventory
with mock.patch('os.kill', side_effect=terminate):
    runpy.run_path(sys.argv[0], run_name='__main__')
"""
        return subprocess.run([python, '-c', runner, str(SCRIPT), *arguments],
                              env=self.env, capture_output=True, text=True)

    def leases(self, value=None):
        target = self.profile / '.leases.json'
        if value is not None:
            self.profile.mkdir(parents=True, exist_ok=True)
            target.write_text(json.dumps(value))
        return json.loads(target.read_text())

    def test_launch_argv_and_private_profile(self):
        result = self.run_cli('start')
        self.assertEqual(result.returncode, 0, result.stderr)
        argv = json.loads((self.home / 'argv').read_text())
        self.assertEqual(argv[:4], ['-g', '-a', '/Applications/Google Chrome Beta.app', '--args'])
        self.assertIn('--remote-debugging-address=127.0.0.1', argv)
        self.assertIn('--remote-debugging-port=9333', argv)
        self.assertIn('--no-startup-window', argv)
        self.assertEqual((self.profile / '.leases.json').stat().st_mode & 0o777, 0o600)
        self.assertIn(f'--user-data-dir={self.profile}', argv)
        self.assertFalse(any('headless' in arg or 'automation' in arg for arg in argv))
        self.assertEqual(self.profile.stat().st_mode & 0o777, 0o700)

    def make_clone(self, name, old=True):
        clone = self.clones / name / 'Google Chrome Beta.app.bundle/Contents/MacOS'
        clone.mkdir(parents=True)
        (clone / 'Google Chrome Beta').write_text('binary')
        if old:
            stamp = time.time() - 3600
            os.utime(self.clones / name, (stamp, stamp))
        return self.clones / name

    def test_launch_clears_unheld_stale_clones_only(self):
        stale = [self.make_clone('code_sign_clone.Ab12Cd'), self.make_clone('code_sign_clone.Zz99yy')]
        held = self.make_clone('code_sign_clone.Held01')
        (self.home / 'held-code_sign_clone.Held01').touch()
        other = self.clones / 'not-a-clone'
        other.mkdir()
        target = self.home / 'outside'
        target.mkdir()
        (target / 'keep').touch()
        link = self.clones / 'code_sign_clone.Link01'
        link.symlink_to(target)
        result = self.run_cli('start')
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertFalse(any(path.exists() for path in stale))
        self.assertIn('cleared 2 stale Chrome Beta bundle copies', result.stderr)
        self.assertTrue(held.exists())
        self.assertTrue(other.exists())
        self.assertTrue(link.is_symlink())
        self.assertTrue((target / 'keep').exists())

    def test_clones_kept_while_running_or_when_lsof_fails(self):
        clone = self.make_clone('code_sign_clone.Keep01')
        (self.home / 'running').touch()
        self.leases({'existing': int(time.time()) + 1800})
        result = self.run_cli('start')
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertTrue(clone.exists())
        (self.home / 'running').unlink()
        self.leases({})
        (self.home / 'lsof_broken').touch()
        result = self.run_cli('start')
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertTrue(clone.exists())

    def test_fresh_clone_kept_for_a_concurrent_launch(self):
        fresh = self.make_clone('code_sign_clone.Fresh1', old=False)
        result = self.run_cli('start')
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertTrue(fresh.exists())

    def test_lsof_warning_keeps_clone(self):
        clone = self.make_clone('code_sign_clone.Warn01')
        (self.home / 'lsof_warning').touch()
        result = self.run_cli('start')
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertTrue(clone.exists())

    def test_beta_appearing_after_first_scan_stops_clearing(self):
        clone = self.make_clone('code_sign_clone.Late01')
        (self.home / 'late_beta').touch()
        result = self.run_cli('start', '--lease', 'late')
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('another profile', result.stderr)
        self.assertTrue(clone.exists())
        self.assertFalse((self.home / 'argv').exists())
        self.assertFalse((self.profile / '.leases.json').exists())

    def test_lease_expiry_counts_from_after_cleanup(self):
        self.make_clone('code_sign_clone.Slow01')
        (self.home / 'lsof_slow').touch()
        started = time.time()
        result = self.run_cli('start', '--lease', 'short', '--ttl', '1s')
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertGreaterEqual(self.leases()['short'], int(started) + 2)

    @unittest.skipUnless(sys.version_info >= (3, 11), 'older interpreters skip cleanup')
    def test_inventory_error_does_not_stop_launch(self):
        self.make_clone('code_sign_clone.Inv001')
        (self.home / 'fail-inventory').touch()
        result = self.run_cli('start', python=sys.executable)
        self.assertTrue((self.home / 'inventory-failed').exists(), result.stderr)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertTrue((self.home / 'argv').exists())

    @unittest.skipUnless(Path('/usr/bin/python3').exists(), 'needs macOS system python3')
    def test_old_python_skips_cleanup_and_still_launches(self):
        version = subprocess.run(['/usr/bin/python3', '-c', 'import sys;print(sys.version_info >= (3, 11))'],
                                 capture_output=True, text=True).stdout.strip()
        if version != 'False':
            self.skipTest('system python3 is new enough')
        clone = self.make_clone('code_sign_clone.Old001')
        result = self.run_cli('start', python='/usr/bin/python3')
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertTrue(clone.exists())
        self.assertTrue((self.home / 'argv').exists())

    def test_symlinked_clone_folder_is_refused(self):
        real = self.home / 'elsewhere'
        victim = real / 'code_sign_clone.Vict01'
        victim.mkdir(parents=True)
        stamp = time.time() - 3600
        os.utime(victim, (stamp, stamp))
        self.clones.parent.mkdir(parents=True)
        self.clones.symlink_to(real)
        result = self.run_cli('start')
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertTrue(victim.exists())
        linked_x = self.home / 'other-x'
        (linked_x / 'com.google.Chrome.beta.code_sign_clone/code_sign_clone.Vict02').mkdir(parents=True)
        os.utime(linked_x / 'com.google.Chrome.beta.code_sign_clone/code_sign_clone.Vict02', (stamp, stamp))
        self.clones.unlink()
        self.clones.parent.rmdir()
        self.clones.parent.symlink_to(linked_x)
        (self.home / 'running').unlink(missing_ok=True)
        self.leases({})
        result = self.run_cli('start')
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertTrue((linked_x / 'com.google.Chrome.beta.code_sign_clone/code_sign_clone.Vict02').exists())

    def test_clone_removed_by_chrome_mid_cleanup_does_not_abort_launch(self):
        self.make_clone('code_sign_clone.Gone01')
        stale = self.make_clone('code_sign_clone.Zz0001')
        result = self.run_cli('start', '--lease', 'mine')
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertFalse(stale.exists())
        self.assertIn('mine', self.leases())
        self.assertTrue((self.home / 'argv').exists())

    def test_unavailable_or_malformed_temp_dir_skips_cleanup(self):
        clone = self.make_clone('code_sign_clone.Keep02')
        for marker in ['getconf_fail', 'getconf_relative', 'getconf_not_t']:
            with self.subTest(marker=marker):
                (self.home / marker).touch()
                (self.home / 'running').unlink(missing_ok=True)
                self.leases({})
                result = self.run_cli('start')
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertTrue(clone.exists())
                (self.home / marker).unlink()

    def test_missing_clone_dir_is_fine(self):
        result = self.run_cli('start')
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertFalse(self.clones.exists())

    def test_single_instance_and_status(self):
        (self.home / 'running').touch()
        self.leases({'existing': int(time.time()) + 1800})
        result = self.run_cli('start')
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn('already running', result.stdout)
        self.assertFalse((self.home / 'argv').exists())
        result = self.run_cli('status')
        self.assertEqual(result.returncode, 0, result.stderr)
        for value in ['12345', '9333', '127.0.0.1', str(self.profile)]:
            self.assertIn(value, result.stdout)

    def test_foreign_or_wildcard_listener_refused(self):
        (self.home / 'running').touch()
        for marker in ['foreign', 'unsafe']:
            with self.subTest(marker=marker):
                (self.home / marker).touch()
                result = self.run_cli('start')
                self.assertNotEqual(result.returncode, 0)
                self.assertIn('refusing', result.stderr)
                self.assertNotEqual(self.run_cli('stop').returncode, 0)
                self.assertFalse((self.home / 'argv').exists())
                (self.home / marker).unlink()

    def test_concurrent_starts_launch_once(self):
        self.stub('open', 'import json,sys,time\nfrom pathlib import Path\np=Path.home()\nwith (p/"launches").open("a") as f:f.write("launch\\n")\ntime.sleep(0.1)\n(p/"running").touch()')
        children = [subprocess.Popen(['python3', str(SCRIPT), 'start', '--lease', f'worker-{index}'], env=self.env,
                                    stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
                    for index in range(2)]
        for child in children:
            stdout, stderr = child.communicate(timeout=10)
            self.assertEqual(child.returncode, 0, stderr)
        self.assertEqual((self.home / 'launches').read_text().splitlines(), ['launch'])
        self.assertEqual(set(self.leases()), {'worker-0', 'worker-1'})

    def test_stopped_status_and_stop(self):
        self.assertIn('stopped pid=none', self.run_cli('status').stdout)
        self.assertEqual(self.run_cli('stop').returncode, 0)
        self.assertFalse((self.home / 'argv').exists())

    def test_starting_process_prevents_second_launch(self):
        (self.home / 'starting').touch()
        self.leases({'existing': int(time.time()) + 1800})
        result = self.run_cli('start')
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('already starting', result.stderr)
        self.assertFalse((self.home / 'argv').exists())
        self.assertIn('starting pid=12345', self.run_cli('status').stdout)

    def test_other_beta_profile_refused(self):
        (self.home / 'other_profile').touch()
        result = self.run_cli('start')
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('another profile', result.stderr)
        self.assertFalse((self.home / 'argv').exists())
        self.assertNotEqual(self.run_cli('stop').returncode, 0)

    def test_bare_beta_binary_refused_without_launch(self):
        self.stub('ps', 'import sys\nprint(("12345 " if "-axo" in sys.argv else "") + "/Applications/Google Chrome Beta.app/Contents/MacOS/Google Chrome Beta")')
        result = self.run_cli('start')
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('another profile', result.stderr)
        self.assertFalse((self.home / 'argv').exists())
        self.assertNotEqual(self.run_cli('stop').returncode, 0)

    def test_stop_signals_only_owned_pid(self):
        (self.home / 'running').touch()
        with mock.patch.dict(os.environ, self.env, clear=True):
            module = runpy.run_path(str(SCRIPT), run_name='agent_browser_test')
            def stopped(pid, sig):
                self.assertEqual((pid, sig), (12345, signal.SIGTERM))
                (self.home / 'running').unlink()
            with mock.patch.object(sys, 'argv', ['agent-browser', 'stop']), \
                    mock.patch('os.kill', side_effect=stopped) as kill:
                self.assertEqual(module['main'](), 0)
                kill.assert_called_once_with(12345, signal.SIGTERM)
        self.assertFalse((self.home / 'argv').exists())

    def test_one_lease_release_stops_and_default_name_matches_parent(self):
        self.assertEqual(self.run_cli('start').returncode, 0)
        self.assertEqual(set(self.leases()), {f'pid-{os.getpid()}'})
        result = self.run_cli('release')
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn('stopped pid=none', result.stdout)
        self.assertEqual(self.leases(), {})
        self.assertEqual((self.home / 'signals').read_text(), f'12345 {int(signal.SIGTERM)}\n')

    def test_two_leases_keep_browser_until_last_release(self):
        for name in ('worker-a', 'worker-b'):
            self.assertEqual(self.run_cli('start', '--lease', name).returncode, 0)
        result = self.run_cli('release', 'worker-a')
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn('running pid=12345', result.stdout)
        self.assertEqual(set(self.leases()), {'worker-b'})
        self.assertFalse((self.home / 'signals').exists())
        self.assertNotEqual(self.run_cli('stop').returncode, 0)
        self.assertEqual(self.run_cli('release', 'worker-b').returncode, 0)
        self.assertFalse((self.home / 'running').exists())

    def test_renewal_updates_same_lease(self):
        self.assertEqual(self.run_cli('start', '--lease', 'renew', '--ttl', '1m').returncode, 0)
        expiry = self.leases()['renew']
        self.assertEqual(self.run_cli('start', '--lease', 'renew', '--ttl', '1h').returncode, 0)
        self.assertEqual(set(self.leases()), {'renew'})
        self.assertGreater(self.leases()['renew'], expiry + 3000)
        self.assertIn('renew', self.run_cli('status').stdout)

    def test_expiry_reaps_on_every_lifecycle_entry(self):
        for action in ('reap', 'status', 'release', 'start'):
            with self.subTest(action=action):
                (self.home / 'running').touch()
                self.leases({'expired': int(time.time()) - 1})
                result = self.run_cli(action)
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertIn('agent browser stopped', result.stdout)
                self.assertNotIn('expired', self.leases())
                self.assertEqual((self.home / 'running').exists(), action == 'start')

    def test_reap_prunes_only_expired_leases(self):
        (self.home / 'running').touch()
        self.leases({'expired': 1, 'live': int(time.time()) + 100})
        self.assertEqual(self.run_cli('reap').returncode, 0)
        self.assertEqual(set(self.leases()), {'live'})
        self.assertFalse((self.home / 'signals').exists())

    def test_corrupt_leases_fail_closed_without_replacement_or_signal(self):
        (self.home / 'running').touch()
        self.profile.mkdir(parents=True)
        target = self.profile / '.leases.json'
        for contents in ('{broken', '[]', '{"a":true}', '{"a":0}', '{"a":1.5}',
                         '{"a":1,"a":2}', '{"bad name":1}', '{"a":NaN}'):
            target.write_text(contents)
            for action in ('start', 'release', 'reap', 'status', 'stop'):
                with self.subTest(contents=contents, action=action):
                    result = self.run_cli(action)
                    self.assertNotEqual(result.returncode, 0)
                    self.assertIn('corrupt leases file', result.stderr)
                    self.assertEqual(target.read_text(), contents)
                    self.assertFalse((self.home / 'signals').exists())

    def test_symlink_leases_refused(self):
        self.profile.mkdir(parents=True)
        other = self.home / 'other-leases'
        other.write_text('{}')
        (self.profile / '.leases.json').symlink_to(other)
        self.assertNotEqual(self.run_cli('reap').returncode, 0)
        self.assertFalse((self.home / 'signals').exists())
        self.assertEqual(other.read_text(), '{}')

    def test_invalid_start_arguments_do_not_launch(self):
        for arguments in (('--ttl', '0m'), ('--ttl', 'forever'), ('--lease', '../other')):
            self.assertEqual(self.run_cli('start', *arguments).returncode, 2)
        self.assertFalse((self.home / 'argv').exists())

    def test_unknown_command(self):
        self.assertEqual(self.run_cli('wat').returncode, 2)


if __name__ == '__main__':
    unittest.main()
