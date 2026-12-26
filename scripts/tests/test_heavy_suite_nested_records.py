"""Real nested wrappers, with scoped observation faults; cleanup itself stays native."""
import json
import os
import re
import subprocess
import sys
import threading
import uuid
from concurrent.futures import ThreadPoolExecutor

import pytest
from test_heavy_suite_lock import SCRIPT, env, load_module


def inner_command(fault):
    return [sys.executable, '-c', f'''
import importlib.util, os, sys
spec = importlib.util.spec_from_file_location('heavy_suite', {str(SCRIPT)!r})
m = importlib.util.module_from_spec(spec)
spec.loader.exec_module(m)
native_snapshot, native_identity = m.proc.children_snapshot, m.proc.identity
target = None
injected = False
def snapshot(*args):
    global target, injected
    rows = native_snapshot(*args)
    if not injected:
        injected = True
        if {fault!r} == 'exception':
            raise OSError('injected observation failure')
        target = next(pid for pid, row in rows.items() if row[0] == os.getpid() and row[1] == pid)
        row = rows.pop(target)
        rows.unavailable[target] = m.proc.ProcIdentityUnavailable(
            'injected permission failure', reason='permission', uid=0, ruid=os.getuid(),
            ppid=row[0], pgid=row[1])
    return rows
def identity(pid):
    if pid == target:
        raise m.proc.ProcIdentityUnavailable('injected permission failure', reason='permission', uid=0)
    return native_identity(pid)
m.proc.children_snapshot, m.proc.identity = snapshot, identity
sys.exit(m.run_command([sys.executable, '-c', 'pass'], timeout=5, grace=.1))
''']


@pytest.mark.parametrize('fault', ['permission', 'exception'])
def test_nested_failure_survives_outer_cleanup_and_is_announced(tmp_path, fault):
    result = subprocess.run([sys.executable, str(SCRIPT), '--', *inner_command(fault)],
                            env=env(tmp_path), capture_output=True, text=True, timeout=15)
    assert result.returncode == 70, result.stderr
    directory = tmp_path / '.local/state/golems/runs'
    outer_path, = directory.glob('*.cleanup.json')
    outer = json.loads(outer_path.read_text())
    assert outer['cleanup'] == 'ok' and outer['survivors'] == []
    assert not (directory / (outer['suite_id'] + '.json')).exists()
    nested = directory / outer['suite_id']
    inner_path, = nested.glob(outer['suite_id'] + '.inner-*.json')
    inner = json.loads(inner_path.read_text())
    assert inner['nested'] is True and inner['cleanup'] == 'failed'
    assert inner['suite_id'] == outer['suite_id'] and inner['survivors'] == []
    assert inner['wrapper_pid'] != outer['wrapper_pid']
    assert inner_path.name.startswith(f"{inner['suite_id']}.inner-{inner['wrapper_pid']}-")
    assert inner['wrapper_birth'] and inner['leader_birth'] and inner['members_seen']
    assert inner['members_seen_count'] >= len(inner['members_seen'])
    if fault == 'permission':
        assert inner['reason'] == 'child-exit'
        assert f"identity-unavailable:{inner['leader_pid']}" in inner['incomplete']
        assert inner['identity_unavailable_reasons'][str(inner['leader_pid'])] == [
            {'reason': 'permission', 'uid': 0}]
    else:
        assert inner['reason'] == 'supervision-unavailable'
        assert 'supervision-unavailable' in inner['incomplete']
    assert inner['unattributed_marker_processes'] == []
    assert inner_path.stat().st_mode & 0o777 == 0o600
    assert directory.stat().st_mode & 0o777 == 0o700
    assert nested.stat().st_mode & 0o777 == 0o700
    assert set(directory.iterdir()) == {nested, outer_path}
    assert list(nested.iterdir()) == [inner_path]
    done, = (line for line in result.stderr.splitlines() if 'SUITE DONE' in line)
    assert f"inner_failures=1 (see {nested}/{outer['suite_id']}.inner-*.json)" in done


def test_inner_failure_lookup_skips_history(tmp_path, monkeypatch):
    m = load_module()
    monkeypatch.setenv('HOME', str(tmp_path))
    runs = tmp_path / '.local/state/golems/runs'
    runs.mkdir(parents=True)
    for number in range(10000):
        (runs / f'{number:032x}.cleanup.json').touch()
    suite = uuid.uuid4().hex
    other = uuid.uuid4().hex
    start = threading.Barrier(3, timeout=30)

    def save(job):
        pid, suite_id = job
        record = dict(suite_id=suite_id, wrapper_pid=pid, wrapper_birth=[1, pid])
        start.wait()
        m.save_inner_failure(record, m.SuiteTree(None, suite_id, True), 'cancelled', [])

    scanned = []
    native = os.scandir

    def scan(path):
        scanned.append(m.Path(path))
        return native(path)

    monkeypatch.setattr(os, 'scandir', scan)
    assert m.inner_failure_pointer(suite) == ''
    with ThreadPoolExecutor(max_workers=3) as workers:
        list(workers.map(save, [(1, suite), (2, suite), (3, other)]))
    assert f'inner_failures=2 (see {runs / suite}/{suite}.inner-*.json)' in m.inner_failure_pointer(suite)
    assert 'inner_failures=1' in m.inner_failure_pointer(other)
    assert runs not in scanned


@pytest.mark.parametrize('status', [0, 7])
def test_nested_successful_cleanup_has_no_record_io(monkeypatch, tmp_path, status):
    m = load_module()
    monkeypatch.setenv('HOME', str(tmp_path))
    monkeypatch.setenv('GOLEMS_HEAVY_SUITE_ID', uuid.uuid4().hex)
    def unexpected_write(*args):
        pytest.fail('successful nested cleanup attempted a record write')
    monkeypatch.setattr(m, 'save_run', unexpected_write)
    assert m.run_command([sys.executable, '-c', f'raise SystemExit({status})'], grace=.1) == status
    assert not (tmp_path / '.local').exists()


@pytest.mark.parametrize('status', [0, 7, 124])
def test_nested_failure_caps_members_without_dropping_total(monkeypatch, tmp_path, status):
    m = load_module()
    monkeypatch.setenv('HOME', str(tmp_path))
    suite_id = uuid.uuid4().hex
    monkeypatch.setenv('GOLEMS_HEAVY_SUITE_ID', suite_id)
    native_cleanup = m.cleanup_tree
    def cleanup(tree, child, *args):
        ok, survivors = native_cleanup(tree, child, *args)
        assert ok and not survivors
        # Grow only the historical diagnostic set after native cleanup has finished.
        for pid in range(500000, 517000):
            row = m.proc.ProcIdentity(pid, 1, pid, os.geteuid(), os.getuid(), tree.leader.start)
            tree.known[(pid, row.start)] = row
        tree.incomplete.add('diagnostic-fixture')
        return False, [500000]
    monkeypatch.setattr(m, 'cleanup_tree', cleanup)
    assert m.run_command([sys.executable, '-c', f'raise SystemExit({status})'], grace=.1) == (status or 70)
    path, = (tmp_path / '.local/state/golems/runs' / suite_id).glob(suite_id + '.inner-*.json')
    receipt = json.loads(path.read_text())
    assert len(receipt['members_seen']) == 200
    assert receipt['members_seen_count'] >= 17001
    assert receipt['members_seen'][0]['pid'] == receipt['leader_pid']
    assert receipt['survivors'] == [500000] and receipt['incomplete'] == ['diagnostic-fixture']
    assert path.stat().st_size < 100000


def test_inner_non_oserror_write_keeps_exit(monkeypatch, tmp_path, capsys):
    m = load_module()
    monkeypatch.setenv('HOME', str(tmp_path))
    monkeypatch.setenv('GOLEMS_HEAVY_SUITE_ID', uuid.uuid4().hex)
    native_cleanup = m.cleanup_tree
    def cleanup(*args):
        native_cleanup(*args)
        return False, []
    def broken(*args):
        raise TypeError('injected write failure')
    monkeypatch.setattr(m, 'cleanup_tree', cleanup)
    monkeypatch.setattr(m, 'save_run', broken)
    assert m.run_command([sys.executable, '-c', 'pass'], grace=.1) == 70
    assert capsys.readouterr().err.count('WARNING inner failure record unavailable') == 1


def test_pointer_non_oserror_warns(monkeypatch, capsys):
    m = load_module()
    def broken(*args):
        raise TypeError('injected glob failure')
    monkeypatch.setattr(m.Path, 'glob', broken)
    assert m.inner_failure_pointer(uuid.uuid4().hex) == ''
    assert capsys.readouterr().err.count('WARNING inner failure pointer unavailable') == 1


@pytest.mark.parametrize('nested', [True, False])
def test_all_diagnostic_collections_capped(monkeypatch, tmp_path, nested):
    m = load_module()
    monkeypatch.setenv('HOME', str(tmp_path))
    if nested:
        monkeypatch.setenv('GOLEMS_HEAVY_SUITE_ID', uuid.uuid4().hex)
    else:
        monkeypatch.delenv('GOLEMS_HEAVY_SUITE_ID', raising=False)
    native_cleanup = m.cleanup_tree
    def cleanup(tree, child, *args):
        native_cleanup(tree, child, *args)
        for pid in range(500000, 500250):
            row = m.proc.ProcIdentity(pid, 1, pid, os.geteuid(), os.getuid(), tree.leader.start)
            tree.known[(pid, row.start)] = row
            tree.signalled.append({'pid': pid})
            tree.incomplete.add(str(pid))
            tree.identity_reasons[pid] = [{'reason': str(i)} for i in range(250)]
            tree.unattributed[pid] = {'pid': pid}
        return False, list(range(250))
    monkeypatch.setattr(m, 'cleanup_tree', cleanup)
    assert m.run_command([sys.executable, '-c', 'pass'], grace=.1) == 70
    pattern = '*/*.inner-*.json' if nested else '*.cleanup.json'
    path, = (tmp_path / '.local/state/golems/runs').glob(pattern)
    record = json.loads(path.read_text())
    for field in ('members_seen', 'signalled', 'survivors', 'incomplete',
                  'identity_unavailable_reasons', 'unattributed_marker_processes'):
        assert len(record[field]) == 200, field
        assert record[field + '_total'] >= 250, field
    assert record['signalled'][0]['pid'] == record['leader_pid']
    assert record['signalled'][-1] == {'pid': 500249}
    for key, reasons in record['identity_unavailable_reasons'].items():
        assert len(reasons) == 200
        assert record['identity_unavailable_reasons_totals'][key] == 250


@pytest.mark.parametrize('error', [KeyboardInterrupt, SystemExit])
def test_diagnostics_preserve_base_exceptions(monkeypatch, error):
    m = load_module()
    def broken(*args):
        raise error()
    monkeypatch.setattr(m.Path, 'home', broken)
    with pytest.raises(error):
        m.inner_failure_pointer(uuid.uuid4().hex)
    with pytest.raises(error):
        m.save_inner_failure({}, None, 'fixture', [])


def test_cap_keeps_head_and_tail_without_mutation():
    m = load_module()
    entries = [{'pid': i, 'signal': 'SIGKILL' if i == 250 else 'SIGTERM'} for i in range(251)]
    source = {'signalled': entries, 'identity_unavailable_reasons': {'1': list(range(251))}}
    capped = m.cap_record(source)
    assert capped['signalled'] == entries[:100] + entries[-100:]
    assert capped['signalled_total'] == 251
    assert capped['identity_unavailable_reasons']['1'] == list(range(100)) + list(range(151, 251))
    assert capped['identity_unavailable_reasons_totals']['1'] == 251
    assert len(entries) == len(source['identity_unavailable_reasons']['1']) == 251


@pytest.mark.parametrize('write_number', [1, 2, 3, 4])
@pytest.mark.parametrize('status', [0, 7])
def test_outer_write_failure_keeps_exit(monkeypatch, tmp_path, capsys, write_number, status):
    m = load_module()
    monkeypatch.setenv('HOME', str(tmp_path))
    monkeypatch.delenv('GOLEMS_HEAVY_SUITE_ID', raising=False)
    native_save = m.save_run
    calls = 0
    def broken(*args):
        nonlocal calls
        calls += 1
        if calls == write_number:
            raise TypeError('injected outer write failure')
        return native_save(*args)
    monkeypatch.setattr(m, 'save_run', broken)
    assert m.run_command([sys.executable, '-c', f'raise SystemExit({status})'], grace=.1) == status
    assert capsys.readouterr().err.count('WARNING outer record unavailable') == 1


@pytest.mark.parametrize('error', [KeyboardInterrupt, SystemExit])
def test_outer_write_preserves_base_exceptions(monkeypatch, tmp_path, error):
    m = load_module()
    monkeypatch.setenv('HOME', str(tmp_path))
    monkeypatch.delenv('GOLEMS_HEAVY_SUITE_ID', raising=False)
    def broken(*args):
        raise error()
    monkeypatch.setattr(m, 'save_run', broken)
    with pytest.raises(error):
        m.run_command([sys.executable, '-c', 'pass'], grace=.1)


def test_outer_failure_record_does_not_mask_supervision_error(monkeypatch, tmp_path, capsys):
    m = load_module()
    monkeypatch.setenv('HOME', str(tmp_path))
    monkeypatch.delenv('GOLEMS_HEAVY_SUITE_ID', raising=False)
    native_save = m.save_run
    def broken(path, record):
        if record.get('cleanup') == 'failed':
            raise TypeError('injected recovery write failure')
        return native_save(path, record)
    def unavailable(*args, **kwargs):
        raise m.proc.ProcIdentityUnavailable('injected supervision failure')
    monkeypatch.setattr(m, 'save_run', broken)
    monkeypatch.setattr(m.SuiteTree, 'scan', unavailable)
    assert m.run_command([sys.executable, '-c', 'pass'], grace=.1) == 70
    assert capsys.readouterr().err.count('WARNING outer record unavailable') == 1


MARKER = 'SYNTHETIC-MARKER-5e1c'
FAULT_DRIVER = f'''
import errno, importlib.util, os, signal, sys
script, fault, limit = sys.argv[1:4]
spec = importlib.util.spec_from_file_location('heavy_suite', script)
m = importlib.util.module_from_spec(spec)
spec.loader.exec_module(m)
native_snapshot, calls = m.proc.children_snapshot, []
def broken(*args):
    calls.append(1)
    if fault != 'start' and len(calls) != 3: return native_snapshot(*args)  # Healthy scans first; cleanup scans work.
    if fault == 'own-file': m.proc.identity(0)  # Raises inside proc_identity.py.
    raise OSError(12, 'denied {MARKER}', '/{MARKER}/python') from KeyError('{MARKER}')  # raised here
setattr(m.proc, 'identity' if fault == 'start' else 'children_snapshot', broken)
class Landing:
    """An `errno` module during whose lookup a cancel lands."""
    @property
    def errorcode(self):
        if fault == 'interrupted': raise KeyboardInterrupt()
        os.kill(os.getpid(), signal.SIGTERM)
        return errno.errorcode
if fault == 'unnameable': m.errno = None  # Naming the cause fails inside the helper.
if fault in ('interrupted', 'cancelled'): m.errno = Landing()
sys.exit(m.run_command([sys.executable, '-c', 'import time; time.sleep(30)', '{MARKER}'], timeout=20, grace=.1,
                       limit_gb=float(limit) if limit else None))
'''
RAISED_AT = next(i for i, line in enumerate(FAULT_DRIVER.splitlines(), 1) if '# raised here' in line)


@pytest.mark.parametrize('limit', ['', '8'])
@pytest.mark.parametrize('nested', [False, True])
@pytest.mark.parametrize('fault', ['start', 'running', 'own-file', 'unnameable', 'interrupted', 'cancelled'])
def test_lost_supervision_names_its_cause_and_nothing_private(tmp_path, fault, nested, limit):
    folder = tmp_path / MARKER  # The directory and the name of the failing file are private too.
    folder.mkdir()
    driver = folder / f'{MARKER}.py'
    driver.write_text(FAULT_DRIVER)
    home = tmp_path / 'home'
    home.mkdir()
    suite_id = uuid.uuid4().hex
    child_env = {**env(home), **({'GOLEMS_HEAVY_SUITE_ID': suite_id} if nested else {})}
    result = subprocess.run([sys.executable, str(driver), str(SCRIPT), fault, limit],
                            env=child_env, capture_output=True, text=True, timeout=30)
    assert result.returncode == (143 if fault == 'cancelled' else 70), result.stderr
    lost, = (line for line in result.stderr.splitlines() if 'supervision unavailable' in line)
    old = 'heavy-suite: ' + ('supervision unavailable; refusing START' if fault == 'start'
                             else 'CLEANUP FAILED; supervision unavailable')
    records = [json.loads(path.read_text()) for path in (home / '.local/state/golems/runs').rglob('*.json')]
    assert len(records) == (0 if fault == 'start' else 1)
    if records and not nested: suite_id = records[0]['suite_id']
    if fault in ('unnameable', 'interrupted'):
        assert lost == old
        assert 'cause' not in records[0]
    else:
        assert lost.startswith(f'{old}; cause=')
        cause, reported = lost[len(f'{old}; cause='):].split(' suite_id=')
        if fault == 'own-file':
            assert re.fullmatch(r'ValueError at proc_identity\.py:\d+', cause)
        else:
            assert cause == f'OSError(ENOMEM) from KeyError at other:{RAISED_AT}'
        assert len(reported) == 32 and (fault == 'start' and not nested or reported == suite_id)
        assert all(record['cause'] == cause for record in records)
    for record in records:
        # A cancel is recorded as the cancel, like the exit status; the lost supervision stays in `incomplete`.
        assert record['reason'] == ('cancelled' if fault == 'cancelled' else 'supervision-unavailable')
        assert record['cleanup'] == 'failed' and 'supervision-unavailable' in record['incomplete']
        assert record['signalled'] and record['survivors'] == []
    written = [path.read_text() for path in home.rglob('*') if path.is_file()]
    for text in (result.stdout, result.stderr, *written):
        assert MARKER not in text


@pytest.mark.parametrize('named', [True, False])
@pytest.mark.parametrize('warning', ['holder record', 'inner failure record', 'inner failure pointer', 'outer record'])
def test_record_warnings_name_the_cause_without_its_text(monkeypatch, tmp_path, capfd, warning, named):
    m = load_module()
    monkeypatch.setenv('HOME', str(tmp_path))
    monkeypatch.delenv('GOLEMS_HEAVY_SUITE_ID', raising=False)
    def broken(*args, **kwargs):
        raise PermissionError(13, f'denied {MARKER}', f'/{MARKER}/record')
    if not named: monkeypatch.setattr(m, 'errno', None, raising=False)
    if warning == 'holder record':
        monkeypatch.setattr(m.os, 'lseek', broken)
        m.write_record(-1, {})
    elif warning == 'inner failure pointer':
        monkeypatch.setattr(m.Path, 'glob', broken)
        assert m.inner_failure_pointer(uuid.uuid4().hex) == ''
    else:
        monkeypatch.setattr(m, 'save_run', broken)
        if warning == 'outer record':
            assert m.run_command([sys.executable, '-c', 'pass'], grace=.1) == 0
        else:
            m.save_inner_failure({'suite_id': uuid.uuid4().hex, 'wrapper_pid': 1, 'wrapper_birth': [1, 1]},
                                 m.SuiteTree(None, '', True), 'fixture', [])
    out, err = capfd.readouterr()
    line, = (line for line in err.splitlines() if 'WARNING' in line)
    expected = f'heavy-suite: WARNING {warning} unavailable'
    if named:
        expected += f': PermissionError(EACCES) at other:{broken.__code__.co_firstlineno + 1}'
    assert line == expected
    assert MARKER not in out + err


def test_cancel_while_naming_a_holder_record_error_still_ends_the_wait(monkeypatch):
    # Outside supervision a signal arrives as an exception; naming a cause must not eat it.
    m = load_module()
    def broken(*args):
        raise PermissionError(13, 'fixture')
    class Landing:
        @property
        def errorcode(self):
            m.exit_for_signal(m.signal.SIGTERM, None)
    monkeypatch.setattr(m.os, 'lseek', broken)
    monkeypatch.setattr(m, 'errno', Landing())
    with pytest.raises(SystemExit) as ended:
        m.write_record(-1, {})
    assert ended.value.code == 143


@pytest.mark.parametrize('status', [0, 7])
def test_outer_directory_failure_warns_once_and_runs(monkeypatch, tmp_path, capsys, status):
    m = load_module()
    monkeypatch.setenv('HOME', str(tmp_path))
    monkeypatch.delenv('GOLEMS_HEAVY_SUITE_ID', raising=False)
    (tmp_path / '.local').write_text('blocked directory')
    marker = tmp_path / 'ran'
    assert m.run_command([sys.executable, '-c',
        f'from pathlib import Path; Path({str(marker)!r}).touch(); raise SystemExit({status})'], grace=.1) == status
    assert marker.exists()
    assert capsys.readouterr().err.count('WARNING outer record unavailable') == 1


@pytest.mark.parametrize('status', [0, 7])
def test_outer_successful_cleanup_unlink_failure_keeps_exit(monkeypatch, tmp_path, capsys, status):
    m = load_module()
    monkeypatch.setenv('HOME', str(tmp_path))
    monkeypatch.delenv('GOLEMS_HEAVY_SUITE_ID', raising=False)
    calls = []
    def broken(path, **kwargs):
        calls.append(path)
        raise OSError('injected unlink failure')
    monkeypatch.setattr(m.Path, 'unlink', broken)
    assert m.run_command([sys.executable, '-c', f'raise SystemExit({status})'], grace=.1) == status
    assert len(calls) == 1
    record = json.loads(calls[0].read_text())
    assert record['cleanup'] == 'ok'
    assert capsys.readouterr().err.count('WARNING outer record unavailable') == 1


def test_dictionary_cap_keeps_head_and_tail_without_mutation():
    m = load_module()
    entries = {str(i): list(range(251)) for i in range(251)}
    capped = m.cap_record({'identity_unavailable_reasons': entries})
    keys = list(entries)[:100] + list(entries)[-100:]
    assert list(capped['identity_unavailable_reasons']) == keys
    assert capped['identity_unavailable_reasons_total'] == 251
    assert capped['identity_unavailable_reasons_totals'] == dict.fromkeys(keys, 251)
    assert capped['identity_unavailable_reasons']['250'] == list(range(100)) + list(range(151, 251))
    assert len(entries) == 251 and len(entries['250']) == 251
