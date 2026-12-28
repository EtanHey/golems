"""guarded-remove kind hub-model: a downloaded Hugging Face model folder and its shared files.

Fixture-only: every path lives under a temporary home, and the public listing is a local HTTP stand-in
(HUB_API is patched; the tool never reads it from the environment). GUARDED_REMOVE_SCRIPT runs the same
cases against another copy of the remover (the master copy for fail-first, mutants for the mutation run).
"""
import contextlib
import hashlib
import http.server
import importlib.machinery
import importlib.util
import io
import json
import os
from pathlib import Path
import shutil
import ssl
import subprocess
import sys
import tempfile
import threading
import time
import types
import unittest
from unittest import mock

SCRIPT = Path(os.environ.get('GUARDED_REMOVE_SCRIPT') or Path(__file__).resolve().parents[1] / 'guarded-remove')
COMMIT = 'c0ffee0000000000000000000000000000000001'
OTHER_COMMIT = 'c0ffee0000000000000000000000000000000002'
WEIGHTS = b'\x00weights\x01' * 4096
VOICE = b'voice-tensor' * 512


def load_module(script=SCRIPT):
    loader = importlib.machinery.SourceFileLoader('guarded_remove_hub', str(script))
    spec = importlib.util.spec_from_loader('guarded_remove_hub', loader)
    module = importlib.util.module_from_spec(spec)
    loader.exec_module(module)
    return module


def git_oid(data):
    return hashlib.sha1(b'blob %d\0' % len(data) + data).hexdigest()


def sha256(data):
    return hashlib.sha256(data).hexdigest()


def xet_hash(data):
    """Stands in for the hub's Xet hash: 64 hex that is NOT the sha256 of the content."""
    return sha256(b'xet:' + data)


class Listing(http.server.BaseHTTPRequestHandler):
    """Serves server.routes[path] = (status, headers, body) or a callable(handler) (path with its query); 404
    otherwise. HEAD gets the same status and headers with no body, as the real hub answers it."""

    def do_HEAD(self):  # noqa: N802 (http.server API)
        self.do_GET(head=True)

    def do_GET(self, head=False):  # noqa: N802 (http.server API)
        self.server.seen.append((self.path, dict(self.headers)))
        self.server.methods.append(('HEAD' if head else 'GET', self.path))
        route = self.server.routes.get(self.path)
        if callable(route):
            route = route(self)
            if route is None:
                return
        status, headers, body = route or (404, {}, b'{"error":"not found"}')
        self.send_response(status)
        for key, value in headers.items():
            self.send_header(key, value)
        if 'Content-Length' not in headers:
            self.send_header('Content-Length', str(len(body)))
        self.end_headers()
        if not head:
            self.wfile.write(body)

    def log_message(self, *args):
        pass


def start_server(test, tls=None):
    """A local stand-in server on 127.0.0.1, https when tls is (cert, key)."""
    server = http.server.ThreadingHTTPServer(('127.0.0.1', 0), Listing)
    server.routes, server.seen, server.methods = {}, [], []
    if tls:
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        context.minimum_version = ssl.TLSVersion.TLSv1_2
        context.load_cert_chain(*tls)
        server.socket = context.wrap_socket(server.socket, server_side=True)
    # Both servers shut down after each case. Poll for shutdown independently of request timeouts.
    thread = threading.Thread(target=server.serve_forever, kwargs={'poll_interval': 0.01}, daemon=True)
    thread.start()
    test.addCleanup(server.server_close)
    test.addCleanup(server.shutdown)
    return server, f'{"https" if tls else "http"}://127.0.0.1:{server.server_address[1]}'


@unittest.skipIf(sys.version_info < (3, 11), 'guarded-remove needs Python 3.11+ (fd-bound removal)')
class HubModelTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        """A throwaway self-signed certificate for 127.0.0.1: the CDN stand-in is a second host over https, as the
        real one is. Only the test's patched context trusts it."""
        openssl = shutil.which('openssl')
        if openssl is None:
            raise unittest.SkipTest('openssl is needed to make the test certificate')
        cls.certs = tempfile.TemporaryDirectory(prefix='guarded-remove-hub-tls-')
        cls.tls = (os.path.join(cls.certs.name, 'cert.pem'), os.path.join(cls.certs.name, 'key.pem'))
        # A small explicit environment: openssl needs no more than a PATH and a home of its own.
        subprocess.run([openssl, 'req', '-x509', '-newkey', 'rsa:2048', '-nodes', '-days', '1', '-subj',
                        '/CN=127.0.0.1', '-addext', 'subjectAltName=IP:127.0.0.1', '-out', cls.tls[0], '-keyout',
                        cls.tls[1]], check=True, capture_output=True,
                       env={'PATH': '/usr/bin:/bin', 'HOME': cls.certs.name, 'LANG': 'C'})

    @classmethod
    def tearDownClass(cls):
        cls.certs.cleanup()

    def setUp(self):
        temp = tempfile.TemporaryDirectory(prefix='guarded-remove-hub-')
        self.addCleanup(temp.cleanup)
        self.base = Path(os.path.realpath(temp.name))
        self.home = self.base / 'home'
        self.hub = self.home / '.cache/huggingface/hub'
        (self.hub / 'blobs').mkdir(parents=True)
        (self.hub / '.locks').mkdir()
        self.bin = self.base / 'bin'
        self.bin.mkdir()
        self.marker = self.base / 'forbidden-called'
        self.stub('lsof', 'exit 1')
        for name in ('rm', 'trash', 'mv', 'rmdir'):
            self.stub(name, f'echo {name} >> "{self.marker}"; exit 99')
        self.server, self.api = start_server(self)
        self.cdn, self.cdn_api = start_server(self, self.tls)
        self.module = load_module()
        scrubbed = mock.patch.dict(os.environ, self.child_env(stubs=False), clear=True)
        scrubbed.start()
        self.addCleanup(scrubbed.stop)
        self.rulings = self.base / 'rulings'
        self.rulings.mkdir()

    # ------------------------------------------------------------ helpers
    def stub(self, name, body):
        path = self.bin / name
        path.write_text('#!/bin/sh\n' + body + '\n')
        path.chmod(0o755)

    def child_env(self, stubs=True, **extra):
        path = os.environ.get('PATH', '/usr/bin:/bin')
        env = {'PATH': str(self.bin) + os.pathsep + path if stubs else path, 'HOME': str(self.home),
               'LANG': 'C.UTF-8', 'TMPDIR': str(self.base)}
        env.update(extra)
        return env

    def run_tool(self, manifest, *args, patches=()):
        path = self.base / 'manifest.json'
        path.write_text(json.dumps(manifest))
        out, err = io.StringIO(), io.StringIO()
        with contextlib.ExitStack() as stack:
            stack.enter_context(mock.patch.dict(os.environ, self.child_env(T3CODE_THREAD_ID='thread:fixture'),
                                                clear=True))
            stack.enter_context(mock.patch.object(self.module, 'passwd_home', lambda: str(self.home), create=True))
            stack.enter_context(mock.patch.object(self.module, 'HUB_API', self.api, create=True))
            stack.enter_context(mock.patch.object(  # trust the CDN stand-in's certificate, and only it
                ssl, '_create_default_https_context', lambda *a, **k: ssl.create_default_context(cafile=self.tls[0])))
            for patch in patches:
                stack.enter_context(patch)
            stack.enter_context(contextlib.redirect_stdout(out))
            stack.enter_context(contextlib.redirect_stderr(err))
            try:
                code = self.module.main(['--manifest', str(path), *args])
            except SystemExit as error:
                code = error.code
        return types.SimpleNamespace(returncode=code, stdout=out.getvalue(), stderr=err.getvalue())

    def rows(self, result):
        return [line.split('\t') for line in result.stdout.splitlines()[1:] if '\t' in line]

    def verdicts(self, result):
        return [row[0] for row in self.rows(result)]

    def preview_id(self, result):
        line = [ln for ln in result.stdout.splitlines() if ln.startswith('preview ')][-1]
        return line.split()[1].rstrip(':')

    def entry(self, folder, ruling=True, **extra):
        row = {'path': str(folder), 'kind': 'hub-model', 'reason': 'fixture', 'authority': 'test ruling, row 0'}
        if ruling:
            row['ruling_file'] = str(self.ruling(folder))
        row.update(extra)
        return row

    def ruling(self, *folders, name='ruling.txt'):
        path = self.rulings / name
        lines = path.read_text().splitlines() if path.exists() else []
        path.write_text('\n'.join(lines + [str(folder) for folder in folders]) + '\n')
        return path

    def listing_path(self, org, name, commit):
        return f'/api/models/{org}/{name}/tree/{commit}?recursive=true'

    def serve(self, org, name, commit, rows, status=200, headers=None, path=None):
        body = json.dumps(rows).encode()
        self.server.routes[path or self.listing_path(org, name, commit)] = (
            status, {'Content-Type': 'application/json', **(headers or {})}, body)

    def model(self, org='acme', name='speech', files=None, commit=COMMIT, large=(), shared=(), serve=True,
              extra_rows=()):
        """Build <hub>/models--org--name the way the hub client does, with one snapshot at commit.
        files: {path: bytes}. large: paths stored as LFS files (blob named by sha256). shared: large paths whose
        blob is a link to a shared file in <hub>/blobs. Returns (folder, rows); serves the rows unless serve=False."""
        files = {'config.json': b'{"model_type": "fixture"}\n', 'tokenizer.json': b'{"tokens": []}\n',
                 'model.safetensors': WEIGHTS} if files is None else files
        if files is not None and not large and 'model.safetensors' in files:
            large = ('model.safetensors',)
        folder = self.hub / f'models--{org}--{name}'
        (folder / 'blobs').mkdir(parents=True, exist_ok=True)
        (folder / 'refs').mkdir(exist_ok=True)
        (folder / 'refs/main').write_text(commit)
        rows = [dict(row) for row in extra_rows]
        for path, data in files.items():
            row = {'type': 'file', 'oid': git_oid(data), 'size': len(data), 'path': path}
            if path in large or path in shared:
                row['lfs'] = {'oid': sha256(data), 'size': len(data), 'pointerSize': 131}
                row['xetHash'] = xet_hash(data)
                blob = sha256(data)
            else:
                blob = git_oid(data)
            rows.append(row)
            stored = folder / 'blobs' / blob
            if not os.path.lexists(stored):
                if path in shared:
                    self.shared_file(data, folder.name, blob)
                    stored.symlink_to(f'../../blobs/{xet_hash(data)[:2]}/{xet_hash(data)}')
                else:
                    stored.write_bytes(data)
            link = folder / 'snapshots' / commit / path
            link.parent.mkdir(parents=True, exist_ok=True)
            link.symlink_to('../' * (len(path.split('/')) + 1) + 'blobs/' + blob)
            for depth in range(1, len(path.split('/'))):
                rows.append({'type': 'directory', 'oid': git_oid(path.encode()), 'size': 0,
                             'path': '/'.join(path.split('/')[:depth])})
        if serve:
            self.serve(org, name, commit, rows)
        self.downloadable(org, name, commit, rows)
        (self.hub / '.locks' / folder.name).mkdir(exist_ok=True)
        (self.hub / '.locks' / folder.name / 'fixture.lock').write_text('')
        return folder, rows

    def revision_path(self, org, name, commit):
        return f'/api/models/{org}/{name}/revision/{commit}'

    def resolve_path(self, org, name, commit, path):
        return f'/{org}/{name}/resolve/{commit}/{path}'

    def downloadable(self, org, name, commit, rows, **flags):
        """Answer like the real hub for a public model, header for header as measured on a public model on
        23 Dec 2026 (GET with Range: bytes=0-0): the revision says private, gated and disabled are false; a small
        file's resolve answers 307 to /api/resolve-cache on the hub, then 206 with ETag = its git oid; a large
        file's answers 302 to a CDN host, then the CDN answers 206 with ETag = its xet hash. The hub's first answer
        carries X-Repo-Commit and X-Linked-Etag (git oid, or sha256 for a large file) and X-Linked-Size."""
        info = {'id': f'{org}/{name}', 'sha': commit, 'private': False, 'gated': False, 'disabled': False, **flags}
        self.server.routes[self.revision_path(org, name, commit)] = (200, {}, json.dumps(info).encode())
        for row in rows:
            if row['type'] == 'file':
                self.answer_download(org, name, commit, row)

    def first_byte(self, size, etag, **extra):
        """A 206 for byte 0 of a file of size bytes; an empty file gets 416 with bytes */0."""
        if size == 0:
            return 416, {'Content-Range': 'bytes */0', 'ETag': f'"{etag}"', **extra}, b''
        return 206, {'Content-Range': f'bytes 0-0/{size}', 'ETag': f'"{etag}"', **extra}, b'x'

    def answer_download(self, org, name, commit, row, hub_headers=None):
        size, resolve = row['size'], self.resolve_path(org, name, commit, row['path'])
        blob = row['lfs']['oid'] if 'lfs' in row else row['oid']
        hub = {'X-Repo-Commit': commit, 'X-Linked-Size': str(size), 'X-Linked-Etag': f'"{blob}"'}
        if 'lfs' in row:
            cdn = f'/xet-bridge-us/{row["xetHash"]}?user_id=public'
            hub.update({'Location': self.cdn_api + cdn, 'X-Xet-Hash': row['xetHash']}, **(hub_headers or {}))
            self.server.routes[resolve] = (302, {k: v for k, v in hub.items() if v is not None}, b'')
            self.cdn.routes[cdn] = self.first_byte(size, row['xetHash'])
        else:
            cache = f'/api/resolve-cache/models/{org}/{name}/{commit}/{row["path"]}?etag=%22{blob}%22'
            hub.update({'Location': cache, 'Content-Range': f'bytes 0-0/{size}'}, **(hub_headers or {}))
            self.server.routes[resolve] = (307, {k: v for k, v in hub.items() if v is not None}, b'')
            self.server.routes[cache] = self.first_byte(size, blob, **{'X-Repo-Commit': commit})
        return resolve

    def tree_cache(self, rows):
        """trees/<commit>.json as the hub client writes it, from listing rows."""
        files = {}
        for row in rows:
            if row['type'] == 'file':
                held = {'size': row['size'], 'blob_id': row['oid']}
                if 'lfs' in row:
                    held.update(lfs_sha256=row['lfs']['oid'], lfs_size=row['size'], xet_hash=row['xetHash'])
                files[row['path']] = held
        return {'format_version': 1, 'files': files}

    @staticmethod
    def own_bytes(folder):
        """Allocated bytes of the folder itself and everything below it, by lstat (no link followed)."""
        total = os.lstat(folder).st_blocks * 512
        for parent, dirs, files in os.walk(folder):
            total += sum(os.lstat(os.path.join(parent, name)).st_blocks * 512 for name in dirs + files)
        return total

    def shared_path(self, data):
        return self.hub / 'blobs' / xet_hash(data)[:2] / xet_hash(data)

    def shared_file(self, data, folder_name, blob):
        path = self.shared_path(data)
        path.parent.mkdir(exist_ok=True)
        if not path.exists():
            path.write_bytes(data)
            path.chmod(0o444)
            (path.parent / (path.name + '.lock')).write_text('')
        with open(path.parent / (path.name + '.refs'), 'a') as refs:
            refs.write(f'{folder_name}/blobs/{blob}\n')

    def user_of(self, data, name='models--other--user'):
        """Another hub folder whose blobs link the shared file of data."""
        folder = self.hub / name / 'blobs'
        folder.mkdir(parents=True)
        (folder / sha256(data)).symlink_to(f'../../blobs/{xet_hash(data)[:2]}/{xet_hash(data)}')
        return folder.parent

    def assert_refused(self, manifest, needle, index=0):
        if isinstance(manifest, dict):
            manifest = [manifest]
        result = self.run_tool(manifest)
        rows = self.rows(result)
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertEqual(rows[index][0], 'REFUSED', result.stdout)
        self.assertIn(needle, rows[index][4])
        return result

    def apply(self, manifest, patches=()):
        preview = self.run_tool(manifest)
        self.assertEqual(self.verdicts(preview), ['ELIGIBLE'] * len(manifest), preview.stdout + preview.stderr)
        return preview, self.run_tool(manifest, '--apply', '--preview', self.preview_id(preview), patches=patches)

    # ------------------------------------------------------------ eligible and applied
    def test_a_public_model_with_shared_files_is_eligible_and_applied(self):
        # Fail-first: master refuses every hub model path ("kind 'hub-model' is not allow-listed"; as a cache
        # row, "cache path is not on the closed cache list").
        files = {'config.json': b'{"model_type": "fixture"}\n', 'tokenizer.json': b'{"tokens": []}\n',
                 'model.safetensors': WEIGHTS, 'voices/af_heart.safetensors': VOICE}
        folder, _ = self.model(files=files, shared=('model.safetensors', 'voices/af_heart.safetensors'))
        shared = [self.shared_path(WEIGHTS), self.shared_path(VOICE)]
        shared_bytes = sum(os.stat(path).st_blocks * 512 for path in shared)
        preview, applied = self.apply([self.entry(folder)])
        row = self.rows(preview)[0]
        self.assertIn('4 snapshot files and 4 blobs proven public by content against 1 listing (c0ffee000000)',
                      row[4])
        self.assertIn('2 shared files', row[4])
        self.assertIn('go with this row', row[4])
        self.assertGreater(int(row[1]), shared_bytes, 'preview bytes must count the shared files that go')
        self.assertEqual(applied.returncode, 0, applied.stdout + applied.stderr)
        self.assertIn('REMOVED', applied.stdout)
        self.assertFalse(folder.exists())
        for path in shared:
            for suffix in ('', '.lock', '.refs'):
                self.assertFalse(os.path.lexists(str(path) + suffix), f'{path.name}{suffix} should be gone')
        self.assertTrue((self.hub / '.locks' / folder.name).is_dir(), '.locks is left alone')
        self.assertFalse(self.marker.exists(), 'the tool must never shell out to rm, trash, mv or rmdir')
        # Exactly the snapshot's commit was asked for (listing, revision, then byte 0 of each file through its
        # redirects: the hub's resolve-cache for a small file, the CDN host for a large one), at preview and again at
        # apply, and no token, cookie or login header was sent at any hop.
        expected = {('GET', self.listing_path('acme', 'speech', COMMIT)),
                    ('GET', self.revision_path('acme', 'speech', COMMIT))}
        expected |= {('GET', self.resolve_path('acme', 'speech', COMMIT, path)) for path in files}
        expected |= {('GET', path) for path in self.server.routes if path.startswith('/api/resolve-cache/')}
        self.assertEqual(len([p for _, p in expected if p.startswith('/api/resolve-cache/')]), 2)
        self.assertEqual(set(self.server.methods), expected)
        self.assertEqual(len(self.server.methods), 2 * len(expected))
        self.assertEqual(sorted(self.cdn.methods), sorted(2 * [('GET', path) for path in self.cdn.routes]))
        self.assertEqual(len(self.cdn.routes), 2)
        for path, headers in self.server.seen + self.cdn.seen:
            self.assertFalse({key.lower() for key in headers} & {'authorization', 'cookie', 'x-hf-token'})
            if '/resolve' in path or '/xet-bridge-us/' in path:
                self.assertEqual(headers.get('Range'), 'bytes=0-0', path)
        receipts = [json.loads(line) for line in
                    (self.home / '.golems/guarded-remove/receipts.jsonl').read_text().splitlines()]
        self.assertEqual([r['verdict'] for r in receipts], ['ELIGIBLE', 'STARTED', 'REMOVED'])
        self.assertTrue(all(r['ruling_sha256'] for r in receipts))

    def test_failed_folder_credits_only_unlinked_blobs(self):
        folder, _ = self.model()
        first, second, _ = sorted((folder / 'blobs').iterdir())
        expected = first.stat().st_blocks * 512
        unlink = os.unlink

        def stop(name, **kwargs):
            if name == second.name:
                raise OSError('fixture second blob')
            unlink(name, **kwargs)

        _, result = self.apply([self.entry(folder)], patches=[mock.patch.object(os, 'unlink', stop)])
        self.assertIn('fixture second blob', result.stderr)
        self.assertFalse(first.exists())
        self.assertTrue(second.exists())
        end = json.loads((self.home / '.golems/guarded-remove/receipts.jsonl').read_text().splitlines()[-1])
        self.assertEqual((end['verdict'], end['bytes']), ('FAILED', expected))

    def test_failed_folder_excludes_blobs_still_linked_elsewhere(self):
        folder, _ = self.model()
        blobs = folder / 'blobs'
        retained = blobs / sha256(WEIGHTS)
        outside = self.base / 'retained'
        os.link(retained, outside)
        expected = sum(path.stat().st_blocks * 512 for path in blobs.iterdir() if path != retained)
        rmdir = os.rmdir

        def stop(name, **kwargs):
            if name == 'blobs':
                raise OSError('fixture folder still present')
            rmdir(name, **kwargs)

        _, result = self.apply([self.entry(folder)], patches=[mock.patch.object(os, 'rmdir', stop)])
        self.assertIn('fixture folder still present', result.stderr)
        self.assertEqual(list(blobs.iterdir()), [])
        self.assertEqual(outside.read_bytes(), WEIGHTS)
        end = json.loads((self.home / '.golems/guarded-remove/receipts.jsonl').read_text().splitlines()[-1])
        self.assertEqual((end['verdict'], end['bytes']), ('FAILED', expected))

    def test_a_model_with_plain_blobs_only_is_eligible(self):
        folder, _ = self.model()
        preview, applied = self.apply([self.entry(folder)])
        self.assertIn('0 shared files (0 bytes) go with this row', self.rows(preview)[0][4])
        self.assertEqual(applied.returncode, 0, applied.stdout + applied.stderr)
        self.assertFalse(folder.exists())

    def test_hub_client_metadata_is_accepted(self):
        folder, rows = self.model(shared=('model.safetensors',), extra_rows=[
            {'type': 'file', 'oid': git_oid(b'not downloaded'), 'size': 14, 'path': 'README.md'}])
        (folder / 'trees').mkdir()
        (folder / 'trees' / f'{COMMIT}.json').write_text(json.dumps(self.tree_cache(rows), indent=1))
        no_exist = folder / '.no_exist' / COMMIT
        no_exist.mkdir(parents=True)
        (no_exist / 'added_tokens.json').write_text('')  # a token name, but an empty marker holds nothing
        (no_exist / '2_Normalize').mkdir()
        (folder / 'refs/pr').mkdir()
        (folder / 'refs/pr/1').write_text(COMMIT)
        _, applied = self.apply([self.entry(folder)])
        self.assertEqual(applied.returncode, 0, applied.stdout + applied.stderr)

    def test_listing_pages_are_followed(self):
        folder, rows = self.model(serve=False)
        first = self.listing_path('acme', 'speech', COMMIT)
        second = first + '&cursor=page2'
        self.serve('acme', 'speech', COMMIT, rows[:1], headers={'Link': f'<{self.api}{second}>; rel="next"'})
        self.serve('acme', 'speech', COMMIT, rows[1:], path=second)
        _, applied = self.apply([self.entry(folder)])
        self.assertEqual(applied.returncode, 0, applied.stdout + applied.stderr)
        self.assertIn(second, [path for path, _ in self.server.seen])

    def test_a_blob_no_snapshot_reaches_is_eligible_only_when_a_listed_commit_has_it(self):
        old = b'{"model_type": "older"}\n'
        folder, rows = self.model(serve=False)
        (folder / 'blobs' / git_oid(old)).write_bytes(old)
        self.serve('acme', 'speech', COMMIT, rows)
        self.assert_refused(self.entry(folder), f'blobs/{git_oid(old)} is reached by no snapshot and fits no row')
        old_row = {'type': 'file', 'oid': git_oid(old), 'size': len(old), 'path': 'old/config.json'}
        self.serve('acme', 'speech', COMMIT, rows + [old_row])
        self.assert_refused(self.entry(folder), 'the download of old/config.json at c0ffee000000 answered HTTP 404')
        self.downloadable('acme', 'speech', COMMIT, [old_row])
        _, applied = self.apply([self.entry(folder)])
        self.assertEqual(applied.returncode, 0, applied.stdout + applied.stderr)

    # ------------------------------------------------------------ refusals
    def test_one_changed_byte_in_a_weight_file_refuses(self):
        with self.subTest('a plain large blob'):
            folder, _ = self.model()
            blob = folder / 'blobs' / sha256(WEIGHTS)
            data = bytearray(blob.read_bytes())
            data[100] ^= 1
            blob.write_bytes(bytes(data))
            self.assert_refused(self.entry(folder), 'content differs from its name')
        with self.subTest('a shared file'):
            folder, _ = self.model(name='voice', files={'model.safetensors': VOICE}, shared=('model.safetensors',))
            path = self.shared_path(VOICE)
            path.chmod(0o644)
            data = bytearray(path.read_bytes())
            data[7] ^= 1
            path.write_bytes(bytes(data))
            self.assert_refused(self.entry(folder), 'differs by content')

    def test_a_file_missing_from_the_listing_refuses(self):
        folder, rows = self.model(serve=False)
        tuned = b'local fine-tune'
        (folder / 'blobs' / git_oid(tuned)).write_bytes(tuned)
        (folder / 'snapshots' / COMMIT / 'adapter.bin').symlink_to('../../blobs/' + git_oid(tuned))
        self.serve('acme', 'speech', COMMIT, rows)
        self.assert_refused(self.entry(folder), 'adapter.bin is not in the public listing of acme/speech')

    def test_a_readable_listing_with_restricted_downloads_refuses(self):
        # The real gated case: the listing answers 200 with no token, but the files need a login.
        folder, rows = self.model(shared=('model.safetensors',))
        for flags, needle in (({'gated': 'auto'}, 'not downloadable by anyone (gated is "auto", not false)'),
                              ({'gated': 'manual'}, 'gated is "manual"'),
                              ({'private': True}, 'private is true'),
                              ({'disabled': True}, 'disabled is true'),
                              ({'gated': None}, 'gated is null')):
            with self.subTest(flags=flags):
                self.downloadable('acme', 'speech', COMMIT, rows, **flags)
                self.assert_refused(self.entry(folder), needle)
        with self.subTest('a missing flag'):
            self.server.routes[self.revision_path('acme', 'speech', COMMIT)] = (
                200, {}, json.dumps({'sha': COMMIT, 'private': False, 'gated': False}).encode())
            self.assert_refused(self.entry(folder), 'disabled is null')
        with self.subTest('the revision answers 401'):
            self.server.routes[self.revision_path('acme', 'speech', COMMIT)] = (401, {}, b'')
            self.assert_refused(self.entry(folder), 'answered HTTP 401: the model is gated')
        for status in (401, 403, 404, 500):
            with self.subTest(status=status):
                self.downloadable('acme', 'speech', COMMIT, rows)
                self.server.routes[self.resolve_path('acme', 'speech', COMMIT, 'config.json')] = (status, {}, b'')
                self.assert_refused(self.entry(folder), f'the download of config.json at c0ffee000000 answered HTTP '
                                                        f'{status} with no login')

    def test_the_download_itself_is_proven_with_no_login(self):
        # Fail-first (ea92c0ca): a HEAD that answered 302 counted as a download, wherever it pointed and whatever
        # the last answer was; each case below except the controls was ELIGIBLE there.
        folder, rows = self.model(shared=('model.safetensors',))
        small = next(row for row in rows if row['path'] == 'config.json')
        large = next(row for row in rows if row['path'] == 'model.safetensors')
        login = '/login?next=%2Facme%2Fspeech'
        self.server.routes[login] = (200, {'Content-Type': 'text/html'}, b'<html>Log in</html>')
        self.cdn.routes['/login'] = (200, {'Content-Type': 'text/html'}, b'<html>Sign in</html>')
        hub_hop = {'X-Repo-Commit': COMMIT, 'X-Linked-Etag': f'"{small["oid"]}"', 'X-Linked-Size': '26'}
        resolve = self.resolve_path('acme', 'speech', COMMIT, 'config.json')
        cases = [
            ('a redirect to the login page', {**hub_hop, 'Location': login},
             'ends at an answer that does not state 26 bytes (it states 19)'),
            ("a redirect to another host's page", {**hub_hop, 'Location': self.cdn_api + '/login'},
             'ends at an answer that does not state 26 bytes (it states 20)'),
            ('a redirect with no Location', hub_hop, 'redirects (302) with no Location'),
            ('a redirect that is not https', {**hub_hop, 'Location': self.cdn_api.replace('https:', 'http:') + '/x'},
             'redirects to an address that is not https (http)'),
            ('no X-Repo-Commit', {k: v for k, v in hub_hop.items() if k != 'X-Repo-Commit'} | {'Location': login},
             'does not answer for commit c0ffee000000 (X-Repo-Commit)'),
            ('another commit', {**hub_hop, 'X-Repo-Commit': OTHER_COMMIT, 'Location': login},
             'does not answer for commit c0ffee000000'),
            ('another file', {**hub_hop, 'X-Linked-Etag': f'"{git_oid(b"other")}"', 'Location': login},
             f'names another file (etag {git_oid(b"other")}'),
            ('no etag', {k: v for k, v in hub_hop.items() if k != 'X-Linked-Etag'} | {'Location': login},
             'names another file (etag None'),
        ]
        self.assertEqual(small['size'], 26)
        for name, headers, needle in cases:
            with self.subTest(name):
                self.downloadable('acme', 'speech', COMMIT, rows)
                self.server.routes[resolve] = (302, headers, b'')
                self.assert_refused(self.entry(folder), f'the download of config.json at c0ffee000000 {needle}')
        with self.subTest('more than 5 redirects'):
            self.downloadable('acme', 'speech', COMMIT, rows)
            self.server.routes[resolve] = (307, {**hub_hop, 'Location': '/hop/1'}, b'')
            for hop in range(1, 7):
                self.server.routes[f'/hop/{hop}'] = (307, {'Location': f'/hop/{hop + 1}'}, b'')
            self.assert_refused(self.entry(folder), 'the download of config.json at c0ffee000000 redirects more '
                                                    'than 5 times')
        cdn_path = f'/xet-bridge-us/{large["xetHash"]}?user_id=public'
        wrong = f'ends at an answer that does not state {large["size"]} bytes (it states'
        for name, answer, needle in (
                ('a wrong size from the CDN', (206, {'Content-Range': f'bytes 0-0/{large["size"] + 1}'}, b'x'),
                 f'{wrong} {large["size"] + 1})'),
                ('no size from the CDN', (206, {}, b'x'), f'{wrong} None)'),
                ('a login page on the CDN', (200, {}, b'<html>Sign in</html>'), f'{wrong} 20)'),
                ('the CDN refuses', (403, {}, b''), 'ends at HTTP 403 with no login')):
            with self.subTest(name):
                self.downloadable('acme', 'speech', COMMIT, rows)
                self.cdn.routes[cdn_path] = answer
                self.assert_refused(self.entry(folder), f'the download of model.safetensors at c0ffee000000 {needle}')
        with self.subTest('control: the hub serving the file itself with a 200 of the full size'):
            self.downloadable('acme', 'speech', COMMIT, rows)
            self.server.routes[resolve] = (200, {'X-Repo-Commit': COMMIT, 'ETag': f'"{small["oid"]}"'},
                                           b'{"model_type": "fixture"}\n')
            self.assertEqual(self.verdicts(self.run_tool([self.entry(folder)])), ['ELIGIBLE'])
        with self.subTest('a file that changes on the hub after the preview is kept'):
            self.downloadable('acme', 'speech', COMMIT, rows)
            manifest = [self.entry(folder)]
            preview = self.run_tool(manifest)
            self.assertEqual(self.verdicts(preview), ['ELIGIBLE'], preview.stdout)
            self.server.routes[resolve] = (307, {**hub_hop, 'X-Linked-Etag': f'"{git_oid(b"new")}"'}, b'')
            applied = self.run_tool(manifest, '--apply', '--preview', self.preview_id(preview))
            self.assertEqual(applied.returncode, 2, applied.stdout + applied.stderr)
            self.assertTrue(folder.is_dir())

    def test_an_empty_file_is_settled_by_etag_and_size(self):
        # No public model with an empty file was found to measure; the hub's own answer settles it: its etag is
        # the empty git blob and the size it states is 0 (a 416 for byte 0 of nothing, or a 200 of length 0).
        folder, rows = self.model(files={'config.json': b'{}\n', 'empty.txt': b''})
        empty = next(row for row in rows if row['path'] == 'empty.txt')
        self.assertEqual(empty['oid'], 'e69de29bb2d1d6434b8b29ae775ad8c2e48c5391')
        cache = next(path for path in self.server.routes if path.startswith('/api/resolve-cache/')
                     and 'empty.txt' in path)
        with self.subTest('416 bytes */0'):
            self.assertEqual(self.verdicts(self.run_tool([self.entry(folder)])), ['ELIGIBLE'])
        with self.subTest('200 of length 0'):
            self.server.routes[cache] = (200, {'ETag': f'"{empty["oid"]}"'}, b'')
            self.assertEqual(self.verdicts(self.run_tool([self.entry(folder)])), ['ELIGIBLE'])
        with self.subTest('the hub names another file'):
            self.answer_download('acme', 'speech', COMMIT, empty,
                                 hub_headers={'X-Linked-Etag': f'"{git_oid(b"x")}"'})
            self.assert_refused(self.entry(folder), 'the download of empty.txt at c0ffee000000 names another file')
        with self.subTest('a 416 that states another size'):
            self.answer_download('acme', 'speech', COMMIT, empty)
            self.server.routes[cache] = (416, {'Content-Range': 'bytes */5'}, b'')
            self.assert_refused(self.entry(folder), 'the download of empty.txt at c0ffee000000 ends at an answer '
                                                    'that does not state 0 bytes (it states 5)')

    def test_a_gated_listing_that_hides_hashes_says_gated(self):
        # A gated listing answers 200 but masks a large file's sha256 and xet hash with '*'.
        folder, rows = self.model(serve=False)
        masked = [dict(row, lfs=dict(row['lfs'], oid='*' * 64), xetHash='*' * 64) if 'lfs' in row else row
                  for row in rows]
        self.serve('acme', 'speech', COMMIT, masked)
        self.assert_refused(self.entry(folder), 'hides the hash of model.safetensors, as it does for a gated model')
        with self.subTest('the gated revision is reported first'):
            self.downloadable('acme', 'speech', COMMIT, rows, gated='manual')
            self.assert_refused(self.entry(folder), 'acme/speech is not downloadable by anyone (gated is "manual"')
            self.assertNotIn(('GET', self.listing_path('acme', 'speech', COMMIT)), self.server.methods[-1:])

    def test_a_certificate_failure_names_the_interpreter(self):
        folder, _ = self.model()
        error = self.module.urllib.error.URLError(self.module.ssl.SSLCertVerificationError(
            1, '[SSL: CERTIFICATE_VERIFY_FAILED] certificate verify failed'))
        with mock.patch.object(self.module.urllib.request.OpenerDirector, 'open', side_effect=error):
            result = self.assert_refused(self.entry(folder), 'cannot verify the TLS certificate')
        self.assertIn(sys.executable, self.rows(result)[0][4])
        self.assertIn('/opt/homebrew/bin/python3', self.rows(result)[0][4])

    def test_a_link_from_another_folder_into_this_model_refuses(self):
        folder, _ = self.model(shared=('model.safetensors',))
        project = self.hub / 'models--other--alias' / 'snapshots' / OTHER_COMMIT
        project.mkdir(parents=True)
        (project / 'model.safetensors').symlink_to(f'../../../{folder.name}/blobs/{sha256(WEIGHTS)}')
        self.assert_refused(self.entry(folder), "models--other--alias/snapshots/" + OTHER_COMMIT +
                            "/model.safetensors links into this model's folder and would dangle")
        (project / 'model.safetensors').unlink()
        with self.subTest('through another link first'):
            (project / 'hop').symlink_to(f'../../../{folder.name}/blobs/{sha256(WEIGHTS)}')
            (project / 'via-hop').symlink_to('hop')
            self.assert_refused(self.entry(folder), 'would dangle')
            (project / 'hop').unlink()
            (project / 'via-hop').unlink()
        with self.subTest('control: another folder that uses only the shared file is not refused'):
            self.user_of(WEIGHTS)
            preview = self.run_tool([self.entry(folder)])
            self.assertEqual(self.verdicts(preview), ['ELIGIBLE'], preview.stdout)
            self.assertIn('stay, used by models--other--user', self.rows(preview)[0][4])
        with self.subTest("the model's own links are fine"):
            shutil.rmtree(self.hub / 'models--other--alias')
            _, applied = self.apply([self.entry(folder)])
            self.assertEqual(applied.returncode, 0, applied.stdout + applied.stderr)
            self.assertTrue(self.shared_path(WEIGHTS).is_file(), 'the shared file another folder uses stays')

    def test_model_checks_again_just_before_removing(self):
        folder, _ = self.model()
        link = self.hub / 'datasets--sample--reader' / 'revision'
        open_receipts = self.module.Receipts.open

        def open_log(receipts):
            log = open_receipts(receipts)
            link.parent.mkdir()
            link.symlink_to(folder / 'refs/main')
            return log

        _, result = self.apply([self.entry(folder)], patches=(
            mock.patch.object(self.module.Receipts, 'open', open_log),))
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn('would dangle', result.stderr)
        self.assertEqual(link.read_text(), COMMIT)

    def test_a_link_to_any_name_in_this_model_refuses(self):
        # Fail-first (ea92c0ca): only names in blobs/ counted as this model's, so each link below was not seen
        # and the row was ELIGIBLE, leaving the other folder's link dangling after the apply.
        folder, _ = self.model(shared=('model.safetensors',))
        project = self.hub / 'models--other--alias' / 'snapshots' / OTHER_COMMIT
        project.mkdir(parents=True)
        (project / 'kept').write_text('kept')
        for name, text in (('an alias of its snapshot folder', f'../../../{folder.name}/snapshots/{COMMIT}'),
                           ('a link to its refs/main', f'../../../{folder.name}/refs/main'),
                           ('a link to the folder itself', f'../../../{folder.name}'),
                           ('a link that passes the folder on the way',
                            f'../../../{folder.name}/../models--other--alias/snapshots/{OTHER_COMMIT}/kept')):
            with self.subTest(name):
                (project / 'alias').symlink_to(text)
                try:
                    result = self.assert_refused(self.entry(folder), f'models--other--alias/snapshots/{OTHER_COMMIT}/'
                                                                     "alias links into this model's")
                    self.assertIn("this model's folder and would dangle", self.rows(result)[0][4])
                finally:
                    (project / 'alias').unlink()
        with self.subTest('control: a link inside the other folder only'):
            (project / 'alias').symlink_to('kept')
            self.assertEqual(self.verdicts(self.run_tool([self.entry(folder)])), ['ELIGIBLE'])

    def test_a_model_that_turns_gated_after_the_preview_is_kept(self):
        folder, rows = self.model(shared=('model.safetensors',))
        manifest = [self.entry(folder)]
        preview = self.run_tool(manifest)
        self.assertEqual(self.verdicts(preview), ['ELIGIBLE'], preview.stdout)
        self.downloadable('acme', 'speech', COMMIT, rows, gated='auto')
        applied = self.run_tool(manifest, '--apply', '--preview', self.preview_id(preview))
        self.assertEqual(applied.returncode, 2, applied.stdout + applied.stderr)
        self.assertIn('tree or verdict changed since preview', applied.stderr)
        self.assertTrue(folder.is_dir())
        self.assertTrue(self.shared_path(WEIGHTS).is_file())

    def test_the_tree_cache_must_match_the_listing(self):
        folder, rows = self.model(shared=('model.safetensors',))
        (folder / 'trees').mkdir()
        cache = folder / 'trees' / f'{COMMIT}.json'
        good = self.tree_cache(rows)
        local = {'size': 3, 'blob_id': git_oid(b'abc')}
        for name, data, needle in (
                ('an extra row', {**good, 'files': {**good['files'], 'local.bin': local}},
                 'holds a row that does not match the public listing (local.bin)'),
                ('a changed row', {**good, 'files': {**good['files'], 'config.json': local}},
                 'holds a row that does not match the public listing (config.json)'),
                ('an extra field', {**good, 'files': {**good['files'], 'config.json': dict(
                    good['files']['config.json'], note='x')}},
                 'holds a row that does not match the public listing (config.json)'),
                ('an extra key', {**good, 'note': 'x'}, 'is not a format_version 1 tree cache'),
                ('another format', {**good, 'format_version': 2}, 'is not a format_version 1 tree cache')):
            with self.subTest(name):
                cache.write_text(json.dumps(data))
                self.assert_refused(self.entry(folder), f'trees/{COMMIT}.json ' + needle.split(' (')[0])
        with self.subTest('extra text'):
            cache.write_text(json.dumps(good) + '\nlocal notes')
            self.assert_refused(self.entry(folder), f'trees/{COMMIT}.json is not JSON')
        # Fail-first (ea92c0ca): each case below was ELIGIBLE there. A null row for an unlisted path matched the
        # missing row (None == None); a key twice kept only its last copy, which a reader may not do.
        # In each "twice" case the last copy is the right one, so a reader that keeps the last copy saw no problem.
        rest = json.dumps(good['files'])[1:-1]
        self.assertIn('"config.json": {"size": ', rest)
        for name, raw, needle in (
                ('a null row for an unlisted path', json.dumps({**good, 'files': {**good['files'], 'local.bin': None}}),
                 'holds a row that does not match the public listing (local.bin)'),
                ('a key twice in a row', '{"format_version": 1, "files": {' + rest.replace(
                    '"config.json": {', '"config.json": {"size": 3, ', 1) + '}}', 'holds a key twice in one object'),
                ('a path twice', '{"format_version": 1, "files": {"config.json": ' + json.dumps(local) + ', '
                 + rest + '}}', 'holds a key twice in one object'),
                ('files twice', '{"format_version": 1, "files": {"local.bin": ' + json.dumps(local) + '}, "files": '
                 + json.dumps(good['files']) + '}', 'holds a key twice in one object'),
                ('format_version true', json.dumps({**good, 'format_version': True}),
                 'is not a format_version 1 tree cache')):
            with self.subTest(name):
                cache.write_text(raw)
                self.assert_refused(self.entry(folder), f'trees/{COMMIT}.json ' + needle.split(' (')[0])
        with self.subTest('a tree cache for a commit with no snapshot is checked against its own listing'):
            cache.write_text(json.dumps(good))
            other = folder / 'trees' / f'{OTHER_COMMIT}.json'
            other.write_text(json.dumps(good))
            self.serve('acme', 'speech', OTHER_COMMIT, [])
            self.downloadable('acme', 'speech', OTHER_COMMIT, [])
            self.assert_refused(self.entry(folder), f'trees/{OTHER_COMMIT}.json holds a row that does not match')
            other.unlink()
        _, applied = self.apply([self.entry(folder)])
        self.assertEqual(applied.returncode, 0, applied.stdout + applied.stderr)

    def test_shared_lock_and_refs_are_read_before_they_go(self):
        folder, _ = self.model(shared=('model.safetensors',))
        path = self.shared_path(WEIGHTS)
        lock, refs = path.parent / (path.name + '.lock'), path.parent / (path.name + '.refs')
        real_refs = refs.read_bytes()
        with self.subTest('a lock that is not empty'):
            lock.write_text('pid 123')
            self.assert_refused(self.entry(folder), f'{path.name[:12]}.lock is not empty')
            lock.write_text('')
        for name, data in (('extra text', real_refs + b'kept for later\n'),
                           ('no final newline', real_refs[:-1]),
                           ('a blank line', real_refs + b'\n'),
                           ('a path out of the hub', b'../../elsewhere/blobs/' + b'a' * 64 + b'\n'),
                           ('another folder kind', b'notes--a--b/blobs/' + b'a' * 64 + b'\n')):
            with self.subTest(name):
                refs.write_bytes(data)
                self.assert_refused(self.entry(folder), f'{path.name[:12]}.refs holds a line that is not')
        refs.write_bytes(real_refs + f'datasets--x--y/blobs/{"b" * 40}\n'.encode())
        _, applied = self.apply([self.entry(folder)])
        self.assertEqual(applied.returncode, 0, applied.stdout + applied.stderr)
        self.assertFalse(os.path.lexists(refs) or os.path.lexists(lock))

    def test_a_listing_row_that_disagrees_refuses(self):
        folder, rows = self.model(serve=False, shared=('model.safetensors',))
        weights = next(row for row in rows if row['path'] == 'model.safetensors')
        for change, needle in (({'size': len(WEIGHTS) + 1, 'lfs': dict(weights['lfs'], size=len(WEIGHTS) + 1)},
                                f'the listing says {len(WEIGHTS) + 1} bytes'),
                               ({'xetHash': 'f' * 64}, 'its shared file is not the one the listing names')):
            with self.subTest(change=sorted(change)):
                self.serve('acme', 'speech', COMMIT, [dict(row, **change) if row is weights else row for row in rows])
                self.assert_refused(self.entry(folder), needle)

    def test_listing_errors_refuse(self):
        folder, rows = self.model(serve=False)
        for status, needle in ((401, 'answered HTTP 401: the model is gated'), (404, 'answered HTTP 404: no such'),
                               (500, 'answered HTTP 500'), (307, 'answered HTTP 307: the model moved')):
            with self.subTest(status=status):
                self.serve('acme', 'speech', COMMIT, rows, status=status, headers={'Location': self.api + '/x'})
                self.assert_refused(self.entry(folder), needle)
        with self.subTest('not JSON'):
            self.server.routes[self.listing_path('acme', 'speech', COMMIT)] = (200, {}, b'<html>')
            self.assert_refused(self.entry(folder), 'is not JSON')
        with self.subTest('a malformed row'):
            self.serve('acme', 'speech', COMMIT, [dict(rows[0], oid='nothex')])
            self.assert_refused(self.entry(folder), 'malformed file row')

    def test_a_listing_that_times_out_refuses(self):
        folder, rows = self.model(serve=False)

        def slow(handler):
            time.sleep(1.5)
            return 200, {}, json.dumps(rows).encode()
        self.server.routes[self.listing_path('acme', 'speech', COMMIT)] = slow
        with mock.patch.object(self.module, 'HUB_TIMEOUT', 0.3):
            self.assert_refused(self.entry(folder), 'cannot read the public listing of acme/speech')

    def test_a_next_page_that_is_not_read_refuses(self):
        folder, rows = self.model(serve=False)
        with self.subTest('next page elsewhere'):
            self.serve('acme', 'speech', COMMIT, rows, headers={'Link': '<https://example.com/more>; rel="next"'})
            self.assert_refused(self.entry(folder), 'has a next page that was not read')
        with self.subTest('more pages than the cap'):
            first = self.listing_path('acme', 'speech', COMMIT)
            self.serve('acme', 'speech', COMMIT, rows, headers={'Link': f'<{first}&cursor=x>; rel="next"'})
            self.serve('acme', 'speech', COMMIT, [], path=first + '&cursor=x',
                       headers={'Link': f'<{first}&cursor=x>; rel="next"'})
            with mock.patch.object(self.module, 'HUB_MAX_PAGES', 3):
                self.assert_refused(self.entry(folder), 'more than 3 pages; a next page was not read')

    def test_a_listing_of_another_commit_refuses(self):
        # The snapshot folder says COMMIT, but its files are another revision's: COMMIT's listing names other blobs.
        folder, _ = self.model(serve=False)
        _, public = self.model(name='scratch', files={'config.json': b'{"model_type": "public"}\n',
                                                      'tokenizer.json': b'{"tokens": []}\n',
                                                      'model.safetensors': WEIGHTS}, serve=False)
        shutil.rmtree(self.hub / 'models--acme--scratch')
        self.serve('acme', 'speech', COMMIT, public)
        self.serve('acme', 'speech', OTHER_COMMIT, [])
        self.assert_refused(self.entry(folder), 'config.json differs from the public listing')
        self.assertEqual([p for p, _ in self.server.seen], [self.revision_path('acme', 'speech', COMMIT),
                                                            self.listing_path('acme', 'speech', COMMIT)])

    def test_a_kept_model_refuses(self):
        for name in ('models--BAAI--bge-large-en-v1.5', 'models--baai--BGE-Large-EN-v1.5'):
            with self.subTest(name=name):
                folder = self.hub / name  # refused from the manifest alone, before any disk access
                self.assert_refused(self.entry(folder), 'is on scripts/lib/kept-models.txt')

    def test_a_missing_or_foreign_ruling_refuses(self):
        folder, _ = self.model()
        self.assert_refused(self.entry(folder, ruling=False), "field 'ruling_file' must be a non-empty string")
        other = self.ruling(self.hub / 'models--acme--other', name='other.txt')
        self.assert_refused(self.entry(folder, ruling=False, ruling_file=str(other)),
                            'ruling_file must name the exact target on its own line')

    def test_an_open_file_refuses(self):
        with self.subTest('a shared file'):
            folder, _ = self.model(shared=('model.safetensors',))
            self.stub('lsof', f'case "$*" in *{xet_hash(WEIGHTS)}*) echo "python 1 user"; exit 0;; esac; exit 1')
            self.assert_refused(self.entry(folder), 'busy: a process has a shared file of this model open')
        with self.subTest('a file under the folder'):
            self.stub('lsof', 'case "$*" in *+D*) echo "python 1 user"; exit 0;; esac; exit 1')
            self.assert_refused(self.entry(folder), 'busy')

    def test_a_link_that_leaves_the_hub_refuses(self):
        outside = self.home / 'outside'
        outside.mkdir()
        (outside / 'x').write_bytes(WEIGHTS)
        with self.subTest('a blob link out of the hub'):
            folder, _ = self.model()
            blob = folder / 'blobs' / sha256(WEIGHTS)
            blob.unlink()
            blob.symlink_to('../../../../../outside/x')
            self.assert_refused(self.entry(folder), 'link leaves the hub or is not a shared-file link')
        with self.subTest('an absolute snapshot link'):
            folder, _ = self.model(name='abs')
            link = folder / 'snapshots' / COMMIT / 'config.json'
            target = os.readlink(link)
            link.unlink()
            link.symlink_to(folder / 'blobs' / Path(target).name)
            self.assert_refused(self.entry(folder), 'link leaves the model folder')

    def test_an_unknown_entry_refuses(self):
        for rel, make, needle in (('notes.txt', 'file', 'unknown entry (notes.txt)'),
                                  ('blobs/README', 'file', 'unknown entry (blobs/README)'),
                                  (f'snapshots/{COMMIT}/local.txt', 'file', 'a snapshot holds only links'),
                                  ('snapshots/main', 'dir', 'snapshots holds only <commit> folders'),
                                  ('trees/x.json', 'file', 'trees holds only <commit>.json files'),
                                  (f'.no_exist/{COMMIT}/kept.json', 'data', '.no_exist holds only empty marker')):
            with self.subTest(rel=rel):
                name = 'm' + hashlib.sha1(rel.encode()).hexdigest()[:8]
                folder, _ = self.model(name=name)
                path = folder / rel
                path.parent.mkdir(parents=True, exist_ok=True)
                if make == 'dir':
                    path.mkdir()
                else:
                    path.write_text('x' if make == 'data' else 'local')
                self.assert_refused(self.entry(folder), needle)

    def test_an_incomplete_download_refuses(self):
        folder, _ = self.model()
        (folder / 'blobs' / (sha256(b'part') + '.d811c913.incomplete')).write_bytes(b'part')
        self.assert_refused(self.entry(folder), 'partial download')

    def test_a_login_name_refuses_even_when_public(self):
        for path in ('.env', 'deploy/.netrc', 'keys/id_rsa'):
            with self.subTest(path=path):
                name = 'm' + hashlib.sha1(path.encode()).hexdigest()[:8]
                folder, _ = self.model(name=name, files={path: b'public bytes', 'config.json': b'{}'})
                self.assert_refused(self.entry(folder), 'key and login names are never lifted')

    def test_a_path_that_is_not_a_model_folder_refuses(self):
        for rel in ('.cache/huggingface/hub/datasets--acme--set', '.cache/huggingface/hub/models--gpt2',
                    '.cache/huggingface/hub/models--a--b--c', '.cache/huggingface/hub/models--acme--speech/blobs',
                    '.cache/huggingface/models--acme--speech', '.cache/huggingface/hub/blobs'):
            with self.subTest(rel=rel):
                self.assert_refused(self.entry(self.home / rel), 'path must be exactly ~/.cache/huggingface/hub/')

    # ------------------------------------------------------------ sharing
    def test_a_shared_file_another_model_uses_stays_and_that_model_still_works(self):
        folder, _ = self.model(shared=('model.safetensors',))
        other, _ = self.model(org='other', name='twin', files={'weights.safetensors': WEIGHTS},
                              shared=('weights.safetensors',))
        path = self.shared_path(WEIGHTS)
        refs_before = (path.parent / (path.name + '.refs')).read_bytes()
        preview, applied = self.apply([self.entry(folder)])
        self.assertIn('0 shared files (0 bytes) go with this row', self.rows(preview)[0][4])
        self.assertIn(f'1 shared file ({os.stat(path).st_blocks * 512} bytes) stay, used by models--other--twin',
                      self.rows(preview)[0][4])
        self.assertEqual(applied.returncode, 0, applied.stdout + applied.stderr)
        self.assertFalse(folder.exists())
        self.assertEqual((other / 'snapshots' / COMMIT / 'weights.safetensors').read_bytes(), WEIGHTS)
        self.assertEqual((path.parent / (path.name + '.refs')).read_bytes(), refs_before, '.refs is left as it was')
        self.assertTrue((path.parent / (path.name + '.lock')).exists())

    def test_refs_alone_is_not_trusted(self):
        with self.subTest('.refs names only this model, but another folder links the file: it stays'):
            folder, _ = self.model(shared=('model.safetensors',))
            self.user_of(WEIGHTS)
            preview = self.run_tool([self.entry(folder)])
            self.assertIn('stay, used by models--other--user', self.rows(preview)[0][4])
        with self.subTest('.refs names a folder that no longer links it: it goes'):
            folder, _ = self.model(name='solo', files={'model.safetensors': VOICE}, shared=('model.safetensors',))
            refs = self.shared_path(VOICE).parent / (self.shared_path(VOICE).name + '.refs')
            with open(refs, 'a') as handle:
                handle.write(f'models--gone--model/blobs/{sha256(VOICE)}\n')
            _, applied = self.apply([self.entry(folder)])
            self.assertEqual(applied.returncode, 0, applied.stdout + applied.stderr)
            self.assertFalse(os.path.lexists(self.shared_path(VOICE)))
            self.assertFalse(os.path.lexists(refs))

    def test_two_rows_that_share_a_file(self):
        first, _ = self.model(name='one', shared=('model.safetensors',))
        second, _ = self.model(name='two', files={'w.safetensors': WEIGHTS}, shared=('w.safetensors',))
        path = self.shared_path(WEIGHTS)
        blocks = os.stat(path).st_blocks * 512
        # A folder's own bytes, measured before the preview: ext4 counts 4096 for each folder, APFS counts 0.
        own_first, own_second = self.own_bytes(first), self.own_bytes(second)
        with self.subTest('both eligible: the file goes with the last row, counted once'):
            manifest = [self.entry(first), self.entry(second)]
            preview = self.run_tool(manifest)
            rows = self.rows(preview)
            self.assertEqual(self.verdicts(preview), ['ELIGIBLE', 'ELIGIBLE'], preview.stdout)
            self.assertIn('1 shared file go with row 1', rows[0][4])
            self.assertIn('1 shared file', rows[1][4])
            self.assertIn('go with this row', rows[1][4])
            self.assertLess(int(rows[0][1]), own_first + blocks)
            self.assertGreaterEqual(int(rows[1][1]), own_second + blocks)
        with self.subTest('the other row refused: the file stays'):
            (second / 'stray.txt').write_text('x')
            preview = self.run_tool(manifest)
            self.assertEqual(self.verdicts(preview), ['ELIGIBLE', 'REFUSED'], preview.stdout)
            self.assertIn('stay, used by row 1 (refused)', self.rows(preview)[0][4])
            (second / 'stray.txt').unlink()
        with self.subTest('applied: both folders and the file go'):
            _, applied = self.apply(manifest)
            self.assertEqual(applied.returncode, 0, applied.stdout + applied.stderr)
            self.assertFalse(first.exists() or second.exists())
            self.assertFalse(os.path.lexists(path))

    def test_preview_names_each_shared_file_with_its_removal_row(self):
        files = {'a.safetensors': WEIGHTS, 'b.safetensors': VOICE}
        first, _ = self.model(name='first', files=files, shared=tuple(files))
        second, _ = self.model(name='second', files={'a.safetensors': WEIGHTS}, shared=('a.safetensors',))
        third, _ = self.model(name='third', files={'b.safetensors': VOICE}, shared=('b.safetensors',))
        manifest = [self.entry(folder) for folder in (first, second, third)]
        preview = self.run_tool(manifest)
        self.assertEqual(self.verdicts(preview), ['ELIGIBLE'] * 3, preview.stdout + preview.stderr)
        why = self.rows(preview)[0][4]
        self.assertIn(f'1 shared file go with row 1 ({xet_hash(WEIGHTS)})', why)
        self.assertIn(f'1 shared file go with row 2 ({xet_hash(VOICE)})', why)
        self.assertNotIn('2 shared files go with row 2', why)

    def test_a_shared_file_is_hashed_once_per_run(self):
        first, _ = self.model(name='one', shared=('model.safetensors',))
        second, _ = self.model(name='two', files={'w.safetensors': WEIGHTS}, shared=('w.safetensors',))
        reads = []
        real = self.module.hub_digest

        def counting(dir_fd, name, info, algo, hashes):
            if (unlink := self.module.unlink_key(info), algo) not in hashes:
                reads.append((name, unlink))
            return real(dir_fd, name, info, algo, hashes)
        with mock.patch.object(self.module, 'hub_digest', counting):
            preview = self.run_tool([self.entry(first), self.entry(second)])
        self.assertEqual(self.verdicts(preview), ['ELIGIBLE', 'ELIGIBLE'], preview.stdout)
        self.assertEqual([name for name, _ in reads].count(xet_hash(WEIGHTS)), 1)

    def apply_between_shared_files(self, after_first):
        files = {'model.safetensors': WEIGHTS, 'voice.safetensors': VOICE}
        folder, _ = self.model(files=files, shared=tuple(files))
        first, second = sorted(files.values(), key=xet_hash)
        removed = self.shared_path(first)
        expected = self.own_bytes(folder) + sum(os.stat(str(removed) + suffix).st_blocks * 512
                                               for suffix in ('', '.lock', '.refs'))
        real = os.unlink
        calls = []

        def unlink(name, **kwargs):
            real(name, **kwargs)
            if name == removed.name:
                calls.append(name)
                after_first(second)

        preview, applied = self.apply([self.entry(folder)], patches=(mock.patch.object(os, 'unlink', unlink),))
        self.assertEqual(calls, [removed.name], applied.stdout + applied.stderr)
        self.assertGreater(int(self.rows(preview)[0][1]), expected)
        receipt = (self.home / '.golems/guarded-remove/receipts.jsonl').read_text().splitlines()[-1]
        return applied, json.loads(receipt), expected, second

    def test_each_shared_file_checks_for_late_users(self):
        applied, receipt, expected, second = self.apply_between_shared_files(self.user_of)
        self.assertEqual(applied.returncode, 0, applied.stdout + applied.stderr)
        link = self.hub / 'models--other--user/blobs' / sha256(second)
        self.assertTrue(link.is_file())
        self.assertEqual(link.read_bytes(), second)
        for suffix in ('.lock', '.refs'):
            self.assertTrue(self.shared_path(second).with_suffix(suffix).exists())
        self.assertIn('now used by models--other--user', receipt['why'])
        self.assertEqual(receipt['bytes'], expected)
        self.assertIn(f'\t{expected}\n', applied.stdout)

    def test_failed_second_scan_credits_only_removed_files(self):
        def unknown_users(_):
            (self.hub / 'datasets--other--new').symlink_to('missing')

        applied, receipt, expected, second = self.apply_between_shared_files(unknown_users)
        self.assertEqual(applied.returncode, 1, applied.stdout + applied.stderr)
        self.assertEqual(receipt['verdict'], 'FAILED')
        self.assertIn('is a symlink', receipt['why'])
        self.assertEqual(receipt['bytes'], expected)
        self.assertTrue(self.shared_path(second).is_file())

    def test_final_bytes_exclude_a_shared_file_with_a_late_user(self):
        files = {'model.safetensors': WEIGHTS, 'voice.safetensors': VOICE}
        folder, _ = self.model(files=files, shared=tuple(files))
        removed = self.shared_path(VOICE)
        expected = self.own_bytes(folder) + sum(os.stat(str(removed) + suffix).st_blocks * 512
                                               for suffix in ('', '.lock', '.refs'))
        real = self.module.remove_bound

        def add_user(bound, ids, **kwargs):
            real(bound, ids, **kwargs)
            self.user_of(WEIGHTS)

        preview, applied = self.apply([self.entry(folder)], patches=(
            mock.patch.object(self.module, 'remove_bound', add_user),))
        self.assertEqual(applied.returncode, 0, applied.stdout + applied.stderr)
        self.assertTrue(self.shared_path(WEIGHTS).exists())
        self.assertFalse(removed.exists())
        self.assertGreater(int(self.rows(preview)[0][1]), expected)
        self.assertIn(f'REMOVED\t{folder}\t{expected}\n', applied.stdout)
        receipt = (self.home / '.golems/guarded-remove/receipts.jsonl').read_text().splitlines()[-1]
        self.assertEqual(json.loads(receipt)['bytes'], expected)

    def test_final_bytes_exclude_a_changed_sidecar(self):
        folder, _ = self.model(shared=('model.safetensors',))
        blob = self.shared_path(WEIGHTS)
        refs = blob.with_suffix('.refs')
        expected = self.own_bytes(folder) + blob.stat().st_blocks * 512
        real = self.module.remove_bound

        def change_refs(bound, ids, **kwargs):
            real(bound, ids, **kwargs)
            refs.write_bytes(b'changed')

        preview, applied = self.apply([self.entry(folder)], patches=(
            mock.patch.object(self.module, 'remove_bound', change_refs),))
        self.assertEqual(applied.returncode, 0, applied.stdout + applied.stderr)
        self.assertEqual(refs.read_bytes(), b'changed')
        self.assertFalse(blob.exists())
        self.assertGreater(int(self.rows(preview)[0][1]), expected)
        self.assertIn(f'REMOVED\t{folder}\t{expected}\n', applied.stdout)
        receipt = (self.home / '.golems/guarded-remove/receipts.jsonl').read_text().splitlines()[-1]
        self.assertEqual(json.loads(receipt)['bytes'], expected)

    def test_a_new_user_between_preview_and_apply_keeps_the_file(self):
        with self.subTest('before apply: the apply refuses, nothing removed'):
            folder, _ = self.model(shared=('model.safetensors',))
            manifest = [self.entry(folder)]
            preview = self.run_tool(manifest)
            self.assertEqual(self.verdicts(preview), ['ELIGIBLE'], preview.stdout)
            self.user_of(WEIGHTS, 'datasets--other--late')
            applied = self.run_tool(manifest, '--apply', '--preview', self.preview_id(preview))
            self.assertEqual(applied.returncode, 2, applied.stdout + applied.stderr)
            self.assertIn('tree or verdict changed since preview', applied.stderr)
            self.assertTrue(folder.exists())
            self.assertTrue(self.shared_path(WEIGHTS).exists())
        with self.subTest('during apply, after the folder went: the file stays'):
            folder, _ = self.model(name='late', files={'m.safetensors': VOICE}, shared=('m.safetensors',))
            real = self.module.remove_bound

            def then_a_user(bound, ids, **kwargs):
                real(bound, ids, **kwargs)
                self.user_of(VOICE, 'spaces--other--app')
            _, applied = self.apply([self.entry(folder)], patches=(
                mock.patch.object(self.module, 'remove_bound', then_a_user),))
            self.assertEqual(applied.returncode, 0, applied.stdout + applied.stderr)
            self.assertFalse(folder.exists())
            self.assertTrue(self.shared_path(VOICE).exists())
            receipt = (self.home / '.golems/guarded-remove/receipts.jsonl').read_text().splitlines()[-1]
            self.assertIn('1 shared file kept', json.loads(receipt)['why'])
            self.assertIn('now used by spaces--other--app', json.loads(receipt)['why'])


if __name__ == '__main__':
    unittest.main()
