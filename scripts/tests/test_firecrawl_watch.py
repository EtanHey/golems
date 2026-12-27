import contextlib
import io
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
import runpy
import sqlite3
import tempfile
import threading
import time
from types import SimpleNamespace
import unittest

watch = runpy.run_path(str(Path(__file__).resolve().parents[1] / 'fleet/firecrawl-watch.py'))['watch']


class WatchTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name)
        self.root = self.home / '.golems/firecrawl'
        self.root.mkdir(parents=True)
        self.plist = self.home / 'Library/LaunchAgents/com.golems.firecrawl-mcp.plist'
        self.plist.parent.mkdir(parents=True)
        self.plist.write_text('installed')
        self.calls, self.posts, self.waits = [], [], []
        self.diagnostic = 'Could not find service'

    def command(self, *args):
        self.calls.append(args)
        self.assertIn(args[0], ['print', 'bootstrap'])
        return SimpleNamespace(returncode=int(args[0] == 'print' and bool(self.diagnostic)), stderr=self.diagnostic)

    def tick(self, probe, send=None):
        watch(self.home, probe, self.command, self.waits.append, send or (lambda _, line: self.posts.append(line)))

    def test_only_missing_job_loads_after_two_misses(self):
        self.tick(lambda port, path: path == '/health' or len(self.calls) == 2)
        self.assertEqual(self.waits, [30, 5])
        self.assertEqual([args[0] for args in self.calls], ['print', 'bootstrap'])
        self.assertEqual(self.calls[1][-1], str(self.plist))
        self.assertEqual(self.plist.read_text(), 'installed')
        self.assertEqual(len(self.posts), 2)
        self.assertIn('down', self.posts[0])
        self.assertIn('back', self.posts[1])

    def test_loaded_and_unknown_are_left_alone_and_alerts_are_transitions(self):
        for self.diagnostic in ['', 'Permission denied']:
            self.tick(lambda *_: False)
        self.assertEqual([args[0] for args in self.calls], ['print'] * 4)
        self.assertEqual(len(self.posts), 1)
        for _ in range(2):
            self.tick(lambda *_: True)
        self.assertEqual(len(self.posts), 2)

    def test_misses_must_repeat_on_the_same_listener(self):
        self.tick(lambda port, path: bool(self.waits) == (path == '/ready'))
        self.assertEqual(self.waits, [30])
        self.assertEqual(self.calls + self.posts, [])

    def test_install_excludes_probes(self):
        with contextlib.closing(sqlite3.connect(self.root / 'switch.db')) as lock:
            lock.execute('BEGIN IMMEDIATE')
            self.tick(lambda *_: self.fail('probed during install'))

    def test_bad_state_and_missing_relay_do_not_stop_recovery(self):
        for bad in ('{', '{"down":false,"pending":3}'):
            (self.root / 'watch.json').write_text(bad)
            self.calls.clear()
            with contextlib.redirect_stderr(io.StringIO()) as log:
                for _ in range(2):
                    watch(self.home, lambda _, path: path == '/health', self.command, self.waits.append)
            self.assertEqual(log.getvalue().count('no relay configured'), 1)
            self.assertEqual([args[0] for args in self.calls], ['print', 'bootstrap'] * 2)
            self.posts.clear()
            self.tick(lambda *_: True)
            self.assertEqual(len(self.posts), 2)

    def test_watch_deadline_precedes_installer_timeout(self):
        import re
        scripts = Path(__file__).resolve().parents[1]
        alarm = re.search(r'signal\.alarm\((\d+)\)', (scripts / 'fleet/firecrawl-watch.py').read_text())
        wait = re.search(r'busy_timeout=(\d+)', (scripts / 'hooks/firecrawl-services.mjs').read_text())
        self.assertLess(int(alarm[1]) * 1000, int(wait[1]))

    def test_failed_delivery_replays_through_disk_keeper(self):
        def unavailable(*_):
            raise OSError('offline')
        with self.assertRaises(OSError):
            self.tick(lambda *_: False, unavailable)
        inbox = self.home / 'inbox'
        config = self.home / '.golems/ratchet/relay.json'
        config.parent.mkdir()
        config.write_text('{"escalate":{"host":"local","inbox":"' + str(inbox) + '"}}')
        watch(self.home, lambda *_: True, self.command, self.waits.append)
        self.assertEqual(inbox.read_text().count('@orc'), 2)

    def test_healthy_run_cost(self):
        paths = []

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self):
                paths.append(self.path)
                self.send_response_only(200)
                self.end_headers()

        with HTTPServer(('127.0.0.1', 0), Handler) as server:
            port = server.server_port
            self.assertNotIn(port, [3912, 3913])
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            try:
                start, cpu = time.monotonic(), time.process_time()
                self.tick(lambda _, path: watch.__globals__['ready'](port, path))
                print('healthy loopback run including fixture server, seconds wall/cpu',
                      time.monotonic() - start, time.process_time() - cpu)
            finally:
                server.shutdown()
                thread.join()
        self.assertEqual(paths, ['/health', '/ready'])
        self.assertEqual(self.calls + self.posts + self.waits, [])


if __name__ == '__main__':
    unittest.main()
