"""guarded-remove kind model-graph: the state graph the TLA+ model checker TLC writes to disk.

Fixture-only: every path lives under a temporary home, every graph is invented, and no model checker runs. Git is real;
lsof is a stand-in on PATH except in the open-file test. GUARDED_REMOVE_SCRIPT runs the same cases against another copy
of the remover (the base copy for fail-first, mutants for the mutation run).
"""
import contextlib
import importlib.machinery
import importlib.util
import io
import json
import os
from pathlib import Path
import shutil
import stat
import subprocess
import sys
import tempfile
import types
import unittest
from unittest import mock

SCRIPT = Path(os.environ.get('GUARDED_REMOVE_SCRIPT') or Path(__file__).resolve().parents[1] / 'guarded-remove')
HEADER = '''digraph DiskGraph {
node [shape=box,style=rounded]
nodesep=0.35;
subgraph cluster_graph {
color="white";
'''
STATE = r'/\\ door = \"shut\"\n/\\ queue = <<>>'
NEXT = r'/\\ door = \"open\"\n/\\ queue = <<1>>'
FIRST = f'-42 [label="{STATE}",style = filled]\n'
REST = f'''-42 -> 77 [label="Open",color="black",fontcolor="black"];
77 [label="{NEXT}",tooltip="{NEXT}"];
{{rank = same; -42;77;}}
}}
}}'''
DOT = 'strict ' + HEADER + FIRST + REST
COLOURED = DOT.replace('nodesep', 'edge [colorscheme="paired12"]\nnodesep')
LIVENESS = HEADER + f'''"-42.0" [style = filled] [label="{STATE}
#-42.0#"]
"-42.0" -> "77.1" [label="[tf]"];
}}
}}'''
NODES = {'-42': '/\\ door = "shut"\n/\\ queue = <<>>', '77': '/\\ door = "open"\n/\\ queue = <<1>>'}
GRAPH = json.dumps({'nodes': NODES, 'edges': [['-42', '77']]})
WRONG_START = 'does not start like a state graph TLC wrote'


def load_module(script=SCRIPT):
    loader = importlib.machinery.SourceFileLoader('guarded_remove_graph', str(script))
    spec = importlib.util.spec_from_loader('guarded_remove_graph', loader)
    module = importlib.util.module_from_spec(spec)
    loader.exec_module(module)
    return module


@unittest.skipIf(sys.version_info < (3, 11), 'guarded-remove needs Python 3.11+ (fd-bound removal)')
class ModelGraphTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(prefix='guarded-remove-graph-')
        self.addCleanup(temp.cleanup)
        self.base = Path(os.path.realpath(temp.name))
        self.bin, self.home = self.base / 'bin', self.base / 'home'
        self.repo = self.home / 'work/project'
        self.bin.mkdir()
        self.repo.mkdir(parents=True)
        self.lsof('exit 1')
        self.module = load_module()
        self.git('init', '-q')
        (self.repo / '.gitignore').write_text('.build.noindex/\n')
        self.target = self.write('formal/run-1/Fixed.dot', DOT)

    def lsof(self, body):
        (self.bin / 'lsof').write_text(f'#!/bin/sh\n{body}\n')
        (self.bin / 'lsof').chmod(0o755)

    def git(self, *args, repo=None):
        env = {'PATH': os.environ['PATH'], 'HOME': str(self.home), 'GIT_CONFIG_NOSYSTEM': '1'}
        subprocess.run(['git', '-C', str(repo or self.repo), '-c', 'user.name=t', '-c', 'user.email=t@example.com',
                        *map(str, args)], check=True, capture_output=True, env=env)

    def write(self, rel, text, root=None):
        path = (root or self.repo) / '.build.noindex' / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
        return path

    def run_tool(self, target, *args, patches=(), **extra):
        manifest = self.base / 'manifest.json'
        manifest.write_text(json.dumps([{'path': str(target), 'kind': 'model-graph', 'reason': 'fixture',
                                         'authority': 'test ruling', **extra}]))
        env = {'PATH': f'{self.bin}{os.pathsep}{os.environ["PATH"]}', 'HOME': str(self.home), 'LANG': 'C.UTF-8',
               'TMPDIR': str(self.base), 'USER': 'fixture'}
        out, err = io.StringIO(), io.StringIO()
        with contextlib.ExitStack() as stack:
            stack.enter_context(mock.patch.dict(os.environ, env, clear=True))
            stack.enter_context(mock.patch.object(self.module, 'passwd_home', lambda: str(self.home)))
            for patch in patches:
                stack.enter_context(patch)
            stack.enter_context(contextlib.redirect_stdout(out))
            stack.enter_context(contextlib.redirect_stderr(err))
            code = self.module.main(['--manifest', str(manifest), *args])
        return types.SimpleNamespace(returncode=code, stdout=out.getvalue(), text=out.getvalue() + err.getvalue())

    def preview(self, target):
        result = self.run_tool(target)
        self.assertEqual(result.returncode, 0, result.text)
        return result.stdout.split('preview ')[1].split(':')[0]

    def refused(self, target, why, **extra):
        result = self.run_tool(target, **extra)
        self.assertEqual(result.returncode, 1, result.text)
        self.assertIn(why, result.stdout)
        self.assertTrue(os.path.lexists(target))

    def removed(self, target):
        result = self.run_tool(target, '--apply', '--preview', self.preview(target))
        self.assertEqual(result.returncode, 0, result.text)
        self.assertFalse(target.exists())

    # ------------------------------------------------------------ accepted
    def test_removes_each_proven_format_and_nothing_beside_it(self):
        log = self.write('formal/run-1/Fixed.log', 'log')
        cases = {'Fixed.dot': DOT, 'Coloured.dot': COLOURED, 'Fixed_liveness.dot': LIVENESS, 'fixed-graph.json': GRAPH}
        for name, text in cases.items():
            with self.subTest(name):
                self.removed(self.write(f'formal/run-1/{name}', text))
        self.assertTrue(log.exists())

    def test_removes_a_graph_in_a_linked_worktree(self):
        self.git('add', '.gitignore')
        self.git('commit', '-qm', 'base')
        self.git('worktree', 'add', '-q', self.home / 'work/linked')
        self.removed(self.write('Fixed.dot', DOT, self.home / 'work/linked'))

    def test_an_unfinished_dump_is_still_a_graph(self):
        self.removed(self.write('Killed.dot', 'strict ' + HEADER + FIRST + '-42 -> 7'))

    def test_reads_exactly_the_start_and_for_json_the_end(self):
        size = 5 * 1024 ** 3
        with self.target.open('ab') as handle:
            handle.truncate(size)  # sparse: takes no space on disk
        graph = self.write('big-graph.json', GRAPH)
        with graph.open('r+b') as handle:
            handle.seek(size - len(GRAPH))
            handle.write(GRAPH.encode())
        start = (1024 * 1024, 0)
        for target, expected in ((self.target, [start]), (graph, [start, (128, size - 128)])):
            identity = target.stat()
            read, real = [], os.pread

            def recorded(fd, count, offset):
                if os.path.samestat(os.fstat(fd), identity):
                    read.append((count, offset))
                return real(fd, count, offset)
            with self.subTest(target.name):
                result = self.run_tool(target, patches=(mock.patch.object(self.module.os, 'pread', recorded),))
                self.assertEqual(result.returncode, 0, result.text)
                self.assertEqual(read, expected)

    # ------------------------------------------------------------ content
    def test_refuses_a_dot_file_tlc_did_not_write(self):
        cases = {'renamed log': 'TLC2 Version 2.20\nModel checking completed.\n',
                 'ordinary Graphviz': 'digraph G {\n  a -> b [label="next"];\n}\n',
                 'header alone': 'strict ' + HEADER,
                 'header and named nodes': 'strict ' + HEADER + 'start [label="Start here",style = filled]\n}\n}',
                 'numeric node, no state': 'strict ' + HEADER + '-42 [label="Start here",style = filled]\n}\n}',
                 'graph after other text': '// my notes\n' + DOT,
                 'liveness ids that differ': LIVENESS.replace('#-42.0#', '#-43.0#')}
        for name, text in cases.items():
            with self.subTest(name):
                self.refused(self.write('Other.dot', text), WRONG_START)

    def test_refuses_json_that_is_not_the_graph(self):
        cases = {'states': (json.dumps(list(NODES.values())), WRONG_START),
                 'receipt': (json.dumps({'complete': True, 'checks': {}}), WRONG_START),
                 'named nodes': (json.dumps({'nodes': {'a': 'x'}, 'edges': [['a', 'a']]}), WRONG_START),
                 'more than a graph': (json.dumps({'nodes': NODES, 'edges': [['-42', '77']], 'notes': 'mine'}),
                                       'does not end like a saved state graph')}
        for name, (text, why) in cases.items():
            with self.subTest(name):
                self.refused(self.write('other-graph.json', text), why)

    def test_refuses_a_graph_in_json_under_another_name(self):
        for name in ('run.json', 'fixed-states.json', 'counterexample-trace.json', 'fixedgraph.json', 'Fixed-Graph.json'):
            with self.subTest(name):
                self.refused(self.write(name, GRAPH), 'a .json must be named graph.json or end in -graph.json')
        self.removed(self.write('graph.json', GRAPH))

    def test_refuses_other_file_types_whatever_they_hold(self):
        for name in ('Fixed.log', 'Fixed.tla', 'Fixed.cfg', 'Fixed', 'Fixed.dot.gz'):
            with self.subTest(name):
                self.refused(self.write(name, DOT), 'expected one .dot or .json file')

    # ------------------------------------------------------------ place
    def test_refuses_a_graph_outside_the_build_folder_of_its_checkout(self):
        other = self.repo / 'formal/Fixed.dot'
        other.parent.mkdir()
        other.write_text(DOT)
        self.refused(other, 'expected one .dot or .json file below')
        self.refused(self.write('Fixed.dot', DOT, self.home / 'work'), 'not below .build.noindex at the top')
        self.refused(self.write('Fixed.dot', DOT, self.repo / 'sub'), 'not below .build.noindex at the top')
        nested = self.repo / '.build.noindex/clone'
        nested.mkdir()
        self.git('init', '-q', repo=nested)
        self.refused(self.write('clone/Fixed.dot', DOT), 'not below .build.noindex at the top')

    def test_refuses_a_tracked_graph(self):
        self.git('add', '-f', self.target)
        self.refused(self.target, 'Git tracks this file')

    def test_refuses_a_graph_git_does_not_ignore(self):
        (self.repo / '.gitignore').write_text('')
        self.refused(self.target, 'Git does not ignore this file')

    def test_refuses_a_folder_a_symlink_and_a_hard_link(self):
        folder = self.repo / '.build.noindex/Folder.dot'
        folder.mkdir()
        self.refused(folder, 'model-graph: expected one regular file')
        link = self.repo / '.build.noindex/Link.dot'
        link.symlink_to(self.target)
        self.refused(link, 'symlink')
        (self.repo / '.build.noindex/way').symlink_to(self.target.parent)
        self.refused(self.repo / '.build.noindex/way/Fixed.dot', 'symlink')
        os.link(self.target, self.repo / 'second')
        self.refused(self.target, 'model-graph: link count must be one')

    def test_refuses_another_owner(self):
        with mock.patch.object(self.module.os, 'getuid', lambda uid=os.getuid(): uid + 1):
            with self.assertRaisesRegex(self.module.Refused, 'model-graph: other owner'):
                self.module.check_path(self.target, self.home, graph=True)

    def test_common_name_refusals_stay_on(self):
        for name, label in (('token.dot', 'secret'), ('credentials-graph.json', 'secret'), ('old-backup.dot', 'backup')):
            with self.subTest(name):
                self.refused(self.write(name, GRAPH if name.endswith('.json') else DOT), f'the {label} deny list')

    def test_authority_is_required(self):
        self.refused(self.target, "field 'authority' must be a non-empty string", authority='')

    # ------------------------------------------------------------ use and change
    @unittest.skipUnless(shutil.which('lsof'), 'needs lsof')
    def test_refuses_a_graph_another_process_has_open(self):
        (self.bin / 'lsof').unlink()
        with subprocess.Popen([sys.executable, '-c', 'import sys; f = open(sys.argv[1]); print("open", flush=True); '
                               'sys.stdin.read()', str(self.target)], stdin=subprocess.PIPE,
                              stdout=subprocess.PIPE, env={'PATH': os.defpath}) as holder:
            self.assertEqual(holder.stdout.readline(), b'open\n')
            self.refused(self.target, 'busy: a process has a file open')
            holder.stdin.close()

    def opened_during_git(self):
        """Another process opens the graph while Git is asked: lsof says busy from then on."""
        flag, real = self.base / 'opened', self.module.tracked_inside
        self.lsof(f'[ -e "{flag}" ] && echo reader && exit 0; exit 1')

        def slow(target):
            flag.touch()
            return real(target)
        return mock.patch.object(self.module, 'tracked_inside', slow)

    def test_preview_sees_a_reader_that_came_during_the_git_checks(self):
        result = self.run_tool(self.target, patches=(self.opened_during_git(),))
        self.assertEqual(result.returncode, 1, result.text)
        self.assertIn('busy: a process has a file open', result.stdout)

    def test_the_removal_sees_a_reader_that_came_during_the_git_checks(self):
        preview_id = self.preview(self.target)
        real, opened = self.module.remove_entry, self.opened_during_git()

        def removal(*args, **kwargs):
            with opened:
                return real(*args, **kwargs)
        result = self.run_tool(self.target, '--apply', '--preview', preview_id,
                               patches=(mock.patch.object(self.module, 'remove_entry', removal),))
        self.assertEqual(result.returncode, 1, result.text)
        self.assertIn('busy: a process has a file open', result.text)
        self.assertTrue(self.target.exists())

    def test_a_failed_stat_while_binding_leaks_no_descriptor(self):
        real, before = os.fstat, len(os.listdir('/dev/fd'))

        def failing(fd):
            info = real(fd)
            if stat.S_ISREG(info.st_mode):
                raise OSError(5, 'invented')
            return info
        with mock.patch.object(self.module.os, 'fstat', failing), self.assertRaisesRegex(OSError, 'invented'):
            self.module.check_path(self.target, self.home, graph=True)
        self.assertEqual(len(os.listdir('/dev/fd')), before)

    def test_apply_refuses_a_graph_replaced_since_the_preview(self):
        preview_id = self.preview(self.target)
        stamp = self.target.stat()
        other = self.write('formal/run-1/new', DOT)
        os.utime(other, ns=(stamp.st_atime_ns, stamp.st_mtime_ns))
        other.replace(self.target)
        result = self.run_tool(self.target, '--apply', '--preview', preview_id)
        self.assertEqual(result.returncode, 2, result.text)
        self.assertIn('model-graph: tree changed since the preview', result.text)
        self.assertTrue(self.target.exists())

    def test_refuses_a_graph_that_grows_during_the_checks(self):
        self.lsof(f'echo more >> "{self.target}"; exit 1')
        self.refused(self.target, 'model-graph: file changed during verification')

    def test_the_last_check_before_the_unlink_sees_a_change(self):
        """Apply's own first pass is clean; the file changes just before the removal binds it."""
        preview_id = self.preview(self.target)
        real = self.module.remove_entry

        def late(*args, **kwargs):
            with self.target.open('a') as handle:
                handle.write('more')
            return real(*args, **kwargs)
        result = self.run_tool(self.target, '--apply', '--preview', preview_id,
                               patches=(mock.patch.object(self.module, 'remove_entry', late),))
        self.assertEqual(result.returncode, 1, result.text)
        self.assertIn('model-graph: file changed since preview', result.text)
        self.assertTrue(self.target.exists())


if __name__ == '__main__':
    unittest.main()
