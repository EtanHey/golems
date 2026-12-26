"""Run the same watch passes on either side of the change."""
import ctypes
import importlib.util
import inspect
import os
from pathlib import Path
import select
import subprocess
import sys
from types import SimpleNamespace

import pytest


SCRIPT = Path(__file__).resolve().parents[1] / 'hooks/heavy-suite.py'
spec = importlib.util.spec_from_file_location('watch_cost', SCRIPT)
suite = importlib.util.module_from_spec(spec)
spec.loader.exec_module(suite)
proc = suite.proc
WATCH = {'watching': True} if 'watching' in inspect.signature(suite.SuiteTree.scan).parameters else {}


def watch(tree):
    return tree.scan(markers=False, **WATCH)


LEADER = 1000001


def row(pid, parent=1, group=None, birth=1):
    return proc.ProcIdentity(pid, parent, group or pid, os.geteuid(), os.getuid(), (birth, 0))


@pytest.fixture
def table(monkeypatch):
    rows = {pid: row(pid) for pid in range(LEADER, LEADER + 1500)}
    reads = []

    def identity(pid):
        reads.append(pid)
        return rows.get(pid)

    def listing(kind, value, buffer, capacity):
        field = {2: 'pgid', 6: 'ppid'}[kind]
        matches = [pid for pid, item in rows.items() if getattr(item, field) == value]
        count = min(len(matches), len(buffer))
        buffer[:count] = matches[:count]
        return count * ctypes.sizeof(ctypes.c_int)

    monkeypatch.setattr(proc, 'sys', SimpleNamespace(platform='darwin'))
    monkeypatch.setattr(proc, '_libproc', SimpleNamespace(proc_listpids=listing), raising=False)
    monkeypatch.setattr(proc, 'list_pids', lambda: list(rows))
    monkeypatch.setattr(proc, 'identity', identity)
    return suite.SuiteTree(rows[LEADER], 'a' * 32, False), rows, reads


def test_quiet_pass_reads_only_members_and_rechecks_leader(table):
    tree, rows, reads = table
    rows[LEADER + 1] = row(LEADER + 1, LEADER, LEADER)
    watch(tree)
    for _ in range(3):
        reads.clear()
        assert set(watch(tree)) == {LEADER, LEADER + 1}
        assert len(reads) == 3, f'{len(reads)} reads for two members among {len(rows)} processes'
        assert reads.count(LEADER) == 2
    reads.clear()
    tree.scan(markers=False, cleanup=True)
    assert set(reads) == set(rows)


def test_reused_number_links_a_whole_new_chain_in_one_pass(table):
    tree, rows, _ = table
    parent, child, leaf = LEADER + 1, LEADER + 2, LEADER + 3
    rows[parent] = row(parent, LEADER)
    watch(tree)
    rows[child] = row(child, parent, birth=2)
    rows[leaf] = row(leaf, child, birth=3)
    assert set(watch(tree)) == {LEADER, parent, child, leaf}
    del rows[parent]
    rows[child] = row(child, birth=2)
    rows[leaf] = row(leaf, birth=4)
    assert set(watch(tree)) == {LEADER, child}
    assert (leaf, (4, 0)) not in tree.known


def test_group_alone_can_link_an_orphan(table):
    tree, rows, _ = table
    watch(tree)
    rows[LEADER + 2] = row(LEADER + 2, group=LEADER, birth=2)
    assert LEADER + 2 in watch(tree)


def test_wide_job_uses_one_full_pass(table):
    tree, rows, reads = table
    for pid in range(LEADER + 1, LEADER + 9):
        rows[pid] = row(pid, LEADER, LEADER)
    watch(tree)
    reads.clear()
    watch(tree)
    assert set(reads) == set(rows)


@pytest.mark.skipif(sys.platform != 'darwin', reason='native Darwin filters')
def test_live_wrapper_keeps_fast_checks_until_cancel(tmp_path):
    source = """
import os, runpy, signal, sys
suite = runpy.run_path(sys.argv[1])
proc = suite['proc']
identify, wait = proc.identity, suite['runtime_wait']
passes, reads = [], []
def counted(pid):
    reads.append(pid)
    return identify(pid)
def tick(delay):
    if os.path.exists(os.path.expanduser('~/ready')) and len(passes) < 10:
        passes.append((delay, len(reads)))
        reads.clear()
        if len(passes) == 10: os.kill(os.getpid(), signal.SIGTERM)
    wait(delay)
proc.identity = counted
run = suite['run_command']
run.__globals__['runtime_wait'] = tick
child = "from pathlib import Path; import time; (Path.home() / 'ready').touch(); time.sleep(60)"
assert run([sys.executable, '-c', child], timeout=30, grace=.2) == 143
assert len(passes) == 10 and all(delay <= .02 for delay, _ in passes), passes
assert any(count == 3 for _, count in passes), passes
"""
    subprocess.run([sys.executable, '-B', '-c', source, str(SCRIPT)], check=True,
                   env={'PATH': os.defpath, 'HOME': str(tmp_path)}, timeout=60)


@pytest.mark.parametrize('fault', ['error', 'short', 'full', 'missing-leader', 'errno'])
def test_uncertain_filter_requires_all_identities(table, monkeypatch, fault):
    tree, rows, reads = table

    def broken(kind, value, buffer, capacity):
        buffer[:] = [LEADER] * len(buffer)
        if fault == 'errno':
            ctypes.set_errno(1)
            return 4
        return {'error': -4, 'short': 5, 'full': capacity, 'missing-leader': 0}[fault]

    monkeypatch.setattr(proc._libproc, 'proc_listpids', broken)
    watch(tree)
    assert set(reads) == set(rows)


# The job leader stays up. Its grandchild detaches after the first observation,
# then tells its parent to exit. There is no marker to fall back on.
FAMILY = """
import os, select
parent = os.fork()
if parent:
    os.waitpid(parent, 0)
    print('reaped', flush=True)
    if select.select([0], [], [], 60)[0]: os.read(0, 1)
    os._exit(0)
r, w = os.pipe()
if os.fork():
    os.close(w)
    if select.select([r], [], [], 60)[0]: os.read(r, 1)
    os._exit(0)
os.close(r)
print(os.getpid(), flush=True)
if select.select([0], [], [], 60)[0] and os.read(0, 1):
    os.setsid()
    os.close(w)
    if select.select([0], [], [], 60)[0]: os.read(0, 1)
"""


def test_detach_and_parent_exit_between_passes():
    leader = subprocess.Popen([sys.executable, '-c', FAMILY], env={'PATH': os.defpath},
                              stdin=subprocess.PIPE, stdout=subprocess.PIPE, start_new_session=True)
    try:
        assert select.select([leader.stdout], [], [], 30)[0]
        pid = int(leader.stdout.readline())
        tree = suite.SuiteTree(proc.identity(leader.pid), 'b' * 32, False)
        first = watch(tree)[pid]
        assert first.ppid != leader.pid and first.pgid == leader.pid
        assert watch(tree)[pid] == first
        leader.stdin.write(b'1')
        leader.stdin.flush()
        assert select.select([leader.stdout], [], [], 30)[0]
        assert leader.stdout.readline() == b'reaped\n'
        after = watch(tree)[pid]
        assert after.key == first.key and after.pgid == pid and after.ppid != first.ppid
        ok, survivors = suite.cleanup_tree(tree, leader, .2)
        assert ok and not survivors and not proc.same_process(after)
    finally:
        leader.stdin.close()
        if leader.poll() is None: leader.kill()
        leader.wait(timeout=30)
        leader.stdout.close()
