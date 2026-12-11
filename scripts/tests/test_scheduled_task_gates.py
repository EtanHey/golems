"""T3 scheduled-task gates: each condition false -> skip (exit 1), true -> run (exit 0).

State changes only on a passing (run) check. Every check finishes well inside
T3's 60 s gate timeout. Fixtures only: fake `t3`, temp inboxes, temp backup logs.
"""
import json
import os
from pathlib import Path
import subprocess
import sys
import time

import pytest

ROOT = Path(__file__).resolve().parents[2]
GATES = ROOT / 'scripts' / 'gates'
BUDGET_SECONDS = 5
TZ = 'Asia/Jerusalem'  # UTC+2 in December, no DST change near the fixture dates


def gate(name, *args, env=None):
    started = time.monotonic()
    result = subprocess.run([sys.executable, str(GATES / name), *map(str, args)],
                            capture_output=True, text=True, timeout=60,
                            env=dict(os.environ, TZ=TZ, **(env or {})))
    elapsed = time.monotonic() - started
    assert elapsed < BUDGET_SECONDS, '%s took %.1f s' % (name, elapsed)
    assert result.returncode in (0, 1), result.stdout + result.stderr
    return result


def runs(result):
    return result.returncode == 0 and result.stdout.startswith('RUN: ')


def skips(result):
    return result.returncode == 1 and result.stdout.startswith('SKIP: ')


# ---------------------------------------------------------------- orc-triage-gate

def fake_t3(tmp_path, threads, exit_code=0):
    payload = tmp_path / 'threads.json'
    payload.write_text(json.dumps(threads))
    binary = tmp_path / 't3'
    binary.write_text('#!/bin/sh\ncat "%s"\nexit %d\n' % (payload, exit_code))
    binary.chmod(0o755)
    return binary


def thread(**fields):
    base = dict(threadId='t1', status='completed', settled=False, snoozed=False, snoozedUntil=None,
                pendingBackgroundTasks=[], blockedOnThreadWait=False, waitingForInput=False,
                updatedAt='2026-12-11T06:00:00.000Z')
    base.update(fields)
    return base


@pytest.fixture
def orc(tmp_path):
    inbox = tmp_path / 'orc-inbox.md'
    outbox = tmp_path / 'orc-inbox.OUTBOX.md'
    inbox.write_text('a\n')
    state = tmp_path / 'gates' / 'orc.state'

    def check(now, threads=(), t3_exit=0, extra=()):
        t3 = fake_t3(tmp_path, list(threads), t3_exit)
        return gate('orc-triage-gate', '--state', state, '--inbox', inbox, '--inbox', outbox,
                    '--t3-bin', t3, '--now', now, *extra)

    check.inbox, check.outbox, check.state = inbox, outbox, state
    return check


def test_orc_first_check_runs_and_records_baseline(orc):
    result = orc('2026-12-11T09:00:00+02:00')
    assert runs(result) and 'no state yet' in result.stdout
    saved = json.loads(orc.state.read_text())
    assert saved['inbox'] == {str(orc.inbox): 2, str(orc.outbox): None}


def test_orc_nothing_changed_skips_and_keeps_state(orc):
    orc('2026-12-11T09:00:00+02:00')
    before = orc.state.read_bytes()
    result = orc('2026-12-11T09:30:00+02:00')
    assert skips(result), result.stdout
    assert orc.state.read_bytes() == before


def test_orc_inbox_growth_runs_once(orc):
    orc('2026-12-11T09:00:00+02:00')
    with orc.inbox.open('a') as handle:
        handle.write('new mail\n')
    grown = orc('2026-12-11T09:10:00+02:00')
    assert runs(grown) and 'inbox changed' in grown.stdout
    assert skips(orc('2026-12-11T09:20:00+02:00'))


def test_orc_outbox_appearing_runs(orc):
    orc('2026-12-11T09:00:00+02:00')
    orc.outbox.write_text('reply\n')
    assert runs(orc('2026-12-11T09:10:00+02:00'))


def test_orc_reads_inbox_sizes_never_contents(orc):
    orc('2026-12-11T09:00:00+02:00')
    with orc.inbox.open('a') as handle:
        handle.write('secret body\n')
    orc.inbox.chmod(0o000)
    try:
        result = orc('2026-12-11T09:10:00+02:00')
    finally:
        orc.inbox.chmod(0o600)
    assert runs(result) and 'inbox changed' in result.stdout and 'fail open' not in result.stdout


@pytest.mark.parametrize('last, now, due', [
    ('2026-12-11T09:00:00+02:00', '2026-12-11T09:59:00+02:00', False),  # slot not reached
    ('2026-12-11T09:00:00+02:00', '2026-12-11T10:30:00+02:00', True),   # slot passed since last pass
    ('2026-12-11T10:05:00+02:00', '2026-12-11T12:00:00+02:00', False),  # already passed after the slot
    ('2026-12-10T09:00:00+02:00', '2026-12-11T08:00:00+02:00', True),   # yesterday's slot was missed
])
def test_orc_digest_slot(orc, last, now, due):
    orc(last)
    result = orc(now)
    assert (runs(result) and 'digest slot' in result.stdout) if due else skips(result), result.stdout


def test_orc_extra_slot_flag(orc):
    orc('2026-12-11T11:00:00+02:00')
    assert skips(orc('2026-12-11T18:30:00+02:00'))
    orc('2026-12-11T11:00:00+02:00')
    assert runs(orc('2026-12-11T18:30:00+02:00', extra=('--slots', '10:00,18:00')))


def test_orc_new_idle_thread_runs_once(orc):
    orc('2026-12-11T09:00:00+02:00')
    idle = [thread()]  # updated 06:00Z = 08:00 local, 70 min before the check
    first = orc('2026-12-11T09:10:00+02:00', idle)
    assert runs(first) and 'idle over 45 min: t1' in first.stdout
    assert skips(orc('2026-12-11T09:20:00+02:00', idle))
    touched = [thread(updatedAt='2026-12-11T06:10:00.000Z')]
    assert runs(orc('2026-12-11T09:30:00+02:00', touched)), 'a new idle episode fires again'


@pytest.mark.parametrize('fields', [
    dict(updatedAt='2026-12-11T06:50:00.000Z'),           # idle 20 min, under 45
    dict(status='running'),
    dict(status='waiting'),
    dict(settled=True),
    dict(snoozed=True, snoozedUntil='2026-12-11T20:00:00.000Z'),
    dict(pendingBackgroundTasks=['job']),
    dict(blockedOnThreadWait=True),
])
def test_orc_not_idle_threads_skip(orc, fields):
    orc('2026-12-11T09:00:00+02:00')
    assert skips(orc('2026-12-11T09:10:00+02:00', [thread(**fields)]))


def test_orc_expired_snooze_counts_as_idle(orc):
    orc('2026-12-11T09:00:00+02:00')
    expired = [thread(snoozed=True, snoozedUntil='2026-12-11T06:30:00.000Z')]
    assert runs(orc('2026-12-11T09:10:00+02:00', expired))


def test_orc_t3_failure_fails_open(orc):
    orc('2026-12-11T09:00:00+02:00')
    result = orc('2026-12-11T09:10:00+02:00', t3_exit=3)
    assert runs(result) and 'exited 3' in result.stdout and 'fail open' in result.stdout


def test_orc_no_idle_flag_skips_t3(orc):
    orc('2026-12-11T09:00:00+02:00')
    assert skips(orc('2026-12-11T09:10:00+02:00', t3_exit=3, extra=('--no-idle',)))


def test_orc_corrupt_state_runs(orc):
    orc.state.parent.mkdir(parents=True)
    orc.state.write_text('{not json')
    result = orc('2026-12-11T09:10:00+02:00')
    assert runs(result) and 'not JSON' in result.stdout
    assert json.loads(orc.state.read_text())['version'] == 1


# ---------------------------------------------------------------- disk-keeper-gate

def test_disk_above_threshold_skips_without_state(tmp_path):
    state = tmp_path / 'disk.state'
    result = gate('disk-keeper-gate', '--below-gib', 0, '--path', tmp_path, '--state', state)
    assert skips(result) and 'GiB available' in result.stdout
    assert not state.exists()


def test_disk_below_threshold_runs_and_records(tmp_path):
    state = tmp_path / 'disk.state'
    result = gate('disk-keeper-gate', '--below-gib', 10 ** 9, '--path', tmp_path, '--state', state)
    assert runs(result)
    stats = os.statvfs(str(tmp_path))
    recorded = json.loads(state.read_text())['available_bytes']
    assert abs(recorded - stats.f_bavail * stats.f_frsize) < 1024 ** 3


def test_disk_unmeasurable_fails_open(tmp_path):
    result = gate('disk-keeper-gate', '--path', tmp_path / 'missing', '--state', tmp_path / 'disk.state')
    assert runs(result) and 'fail open' in result.stdout


# ---------------------------------------------------------------- backup-late-gate

def receipt(**fields):
    base = dict(backup_log_provenance='real', uploaded=True, verified=True, drive_md5_match=True,
                drive_file=dict(name='2026-12-11.db.gz'), snapshot='/x/2026-12-11.db.gz',
                snapshot_created_at='2026-12-11T01:17:00+00:00')
    base.update(fields)
    return base


@pytest.fixture
def backup(tmp_path):
    log = tmp_path / 'backup-daily.log'
    state = tmp_path / 'backup.state'

    def check(now, receipts=None, extra=()):
        if receipts is not None:
            log.write_text(''.join(r if isinstance(r, str) else json.dumps(r) + '\n' for r in receipts))
        return gate('backup-late-gate', '--log', log, '--state', state, '--now', now, *extra)

    check.log, check.state = log, state
    return check


def test_backup_fresh_skips_without_state(backup):
    result = backup('2026-12-11T12:00:00+00:00', [receipt()])
    assert skips(result) and '10.7 h old' in result.stdout
    assert not backup.state.exists()


def test_backup_late_alarms_once_then_repeats(backup):
    late = backup('2026-12-12T20:00:00+00:00', [receipt()])  # 42.7 h
    assert runs(late) and '42.7 h old' in late.stdout
    assert skips(backup('2026-12-12T21:00:00+00:00'))
    assert runs(backup('2026-12-13T20:30:00+00:00')), 'repeats after 24 h'


def test_backup_repeat_zero_alarms_every_check(backup):
    backup('2026-12-12T20:00:00+00:00', [receipt()])
    assert runs(backup('2026-12-12T21:00:00+00:00', extra=('--repeat-hours', 0)))


def test_backup_newer_backup_clears_alarm(backup):
    backup('2026-12-12T20:00:00+00:00', [receipt()])
    newer = receipt(snapshot_created_at='2026-12-12T19:00:00+00:00')
    assert skips(backup('2026-12-12T21:00:00+00:00', [receipt(), newer]))


@pytest.mark.parametrize('bad', [
    dict(verified=False),
    dict(uploaded=False),
    dict(drive_md5_match=False),
    dict(backup_log_provenance='pytest'),
    dict(drive_file=None),
])
def test_backup_ignores_unproven_receipts(backup, bad):
    newer = receipt(snapshot_created_at='2026-12-12T19:00:00+00:00', **bad)
    assert runs(backup('2026-12-12T20:00:00+00:00', [receipt(), newer]))


def test_backup_legacy_dated_receipt_uses_utc_midnight(backup):
    legacy = receipt()
    del legacy['snapshot_created_at']
    result = backup('2026-12-11T12:00:00+00:00', [legacy])
    assert skips(result) and '2026-12-11T00:00:00+00:00 is 12.0 h old' in result.stdout


def test_backup_skips_garbage_lines(backup):
    result = backup('2026-12-11T12:00:00+00:00', ['not json\n', '[1]\n', receipt(), '{"half'])
    assert skips(result)


def test_backup_missing_log_alarms(backup):
    result = backup('2026-12-11T12:00:00+00:00')
    assert runs(result) and 'unreadable' in result.stdout


def test_backup_no_successful_receipt_alarms(backup):
    result = backup('2026-12-11T12:00:00+00:00', [receipt(verified=False)])
    assert runs(result) and 'no uploaded and verified backup' in result.stdout


def test_backup_future_dated_alarms(backup):
    result = backup('2026-12-10T12:00:00+00:00', [receipt()])
    assert runs(result) and 'future' in result.stdout


# ---------------------------------------------------------------- all gates

@pytest.mark.parametrize('name', ['orc-triage-gate', 'disk-keeper-gate', 'backup-late-gate'])
def test_gate_leaves_no_bytecode_in_checkout(tmp_path, name):
    copy = tmp_path / 'gates'
    copy.mkdir()
    for source in GATES.iterdir():
        if source.is_file():
            (copy / source.name).write_bytes(source.read_bytes())
    subprocess.run([sys.executable, str(copy / name), '--help'], capture_output=True, timeout=30,
                   env={k: v for k, v in os.environ.items() if k != 'PYTHONDONTWRITEBYTECODE'})
    assert not (copy / '__pycache__').exists()


@pytest.mark.parametrize('name', ['orc-triage-gate', 'disk-keeper-gate', 'backup-late-gate'])
def test_gate_is_executable_and_documented(name):
    path = GATES / name
    assert os.access(str(path), os.X_OK)
    doc = (ROOT / 'docs' / 'scheduled-task-gates.md').read_text()
    assert '${HOME}/Gits/golems/scripts/gates/' + name in doc
