"""T3 scheduled-task gates: each condition false -> skip (exit 1), true -> run (exit 0).

State changes only on a passing (run) check. Every check finishes well inside
T3's 60 s gate timeout. Fixtures only: fake `t3`, temp inboxes, temp backup logs.
"""
import fcntl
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


def gate(name, *args, env=None, budget=BUDGET_SECONDS):
    started = time.monotonic()
    result = subprocess.run([sys.executable, str(GATES / name), *map(str, args)],
                            capture_output=True, text=True, timeout=60,
                            env=dict(os.environ, TZ=TZ, **(env or {})))
    elapsed = time.monotonic() - started
    assert elapsed < budget, '%s took %.1f s' % (name, elapsed)
    assert result.returncode in (0, 1), result.stdout + result.stderr
    return result


def runs(result):
    return result.returncode == 0 and result.stdout.startswith('RUN: ')


def skips(result):
    return result.returncode == 1 and result.stdout.startswith('SKIP: ')


# ---------------------------------------------------------------- orc-triage-gate

def fake_t3(tmp_path, threads, exit_code=0):
    payload = tmp_path / 'threads.json'
    payload.write_bytes(threads if isinstance(threads, bytes) else json.dumps(threads).encode())
    binary = tmp_path / 't3'
    binary.write_text('#!/bin/sh\ncat "%s"\nexit %d\n' % (payload, exit_code))
    binary.chmod(0o755)
    return binary


def thread(**fields):
    base = dict(threadId='t1', title='lead thread', status='completed', settled=False, snoozed=False, snoozedUntil=None,
                pendingBackgroundTasks=[], blockedOnThreadWait=False, waitingForInput=False,
                updatedAt='2026-12-11T06:00:00.000Z')
    base.update(fields)
    return base


@pytest.fixture
def orc(tmp_path):
    collab = tmp_path / 'collab'
    collab.mkdir()
    inbox = collab / 'orc-inbox.md'
    outbox = collab / 'orc-inbox.OUTBOX.md'
    inbox.write_text('a\n')
    state = tmp_path / 'gates' / 'orc.state'
    # HOME points into tmp_path, so the default ledger (~/.golems/gates/...) never touches the real one.
    home = tmp_path / 'home'

    def check(now, threads=(), t3_exit=0, extra=()):
        t3 = fake_t3(tmp_path, threads if isinstance(threads, bytes) else list(threads), t3_exit)
        return gate('orc-triage-gate', '--state', state, '--inbox', inbox, '--inbox', outbox,
                    '--t3-bin', t3, '--now', now, *extra, env={'HOME': str(home)})

    check.inbox, check.outbox, check.state = inbox, outbox, state
    check.ledger = home / '.golems' / 'gates' / 'orc-triage-ledger.json'
    check.home = home
    return check


def post(path, heading, body='body line\n'):
    """Append one `### ...` block, as an agent posting to the inbox does."""
    with Path(path).open('a') as handle:
        handle.write('### %s\n%s\n' % (heading, body))


def test_orc_first_check_runs_and_records_baseline(orc):
    result = orc('2026-12-11T09:00:00+02:00')
    assert runs(result) and 'no state yet' in result.stdout
    saved = json.loads(orc.state.read_text())
    assert saved['idle_seen'] == [] and saved['last_pass_at'].startswith('2026-12-11T09:00')


def test_orc_nothing_changed_skips_and_keeps_state(orc):
    orc('2026-12-11T09:00:00+02:00')
    before = orc.state.read_bytes()
    result = orc('2026-12-11T09:30:00+02:00')
    assert skips(result), result.stdout
    assert orc.state.read_bytes() == before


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
    assert json.loads(orc.state.read_text())['version'] == 2


def write_state(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data if isinstance(data, bytes) else json.dumps(data).encode())


# Round 2, item 1: a corrupt or partial state is a fresh baseline (run, then rewrite), never a skip.
@pytest.mark.parametrize('label, corrupt', [
    ('not UTF-8', b'\xff'),
    ('no valid last_pass_at', 'missing'),
    ('no valid last_pass_at', 'garbage'),
    ('in the future', '2027-12-01T10:00:00+02:00'),
    ('field idle_seen', 'seen-missing'),
])
def test_orc_corrupt_or_partial_state_runs_and_rewrites(orc, label, corrupt):
    good = {'version': 2, 'last_pass_at': '2026-12-11T09:00:00+02:00', 'idle_seen': []}
    if isinstance(corrupt, bytes):
        bad = corrupt
    elif corrupt == 'missing':
        bad = {k: v for k, v in good.items() if k != 'last_pass_at'}
    elif corrupt == 'seen-missing':
        bad = {k: v for k, v in good.items() if k != 'idle_seen'}
    else:
        bad = dict(good, last_pass_at=corrupt)
    write_state(orc.state, bad)
    # 09:30: no inbox change, no slot due, no idle thread. Only the bad state can make it run.
    result = orc('2026-12-11T09:30:00+02:00')
    assert runs(result) and label in result.stdout and 'baseline' in result.stdout, result.stdout
    saved = json.loads(orc.state.read_text())
    assert saved['last_pass_at'].startswith('2026-12-11T09:30') and saved['idle_seen'] == []
    assert skips(orc('2026-12-11T09:40:00+02:00')), 'the rewritten state is a working baseline'


def test_orc_state_without_last_pass_still_honours_due_slots(orc):
    """Codex r1 #1: a valid object missing last_pass_at skipped the 10:00 digest two days running."""
    write_state(orc.state, {'version': 1, 'inbox': {str(orc.inbox): 2, str(orc.outbox): None}, 'idle_seen': []})
    assert runs(orc('2026-12-11T11:00:00+02:00'))
    assert runs(orc('2026-12-12T11:00:00+02:00')), 'next day the 10:00 slot is due again'


# Round 2, item 2: one wall-clock budget across every t3 call, timeout fails open.
@pytest.mark.parametrize('script', ['sleep 30', 'exec sleep 30'])
def test_orc_slow_t3_fails_open_inside_the_budget(orc, tmp_path, script):
    orc('2026-12-11T09:00:00+02:00')
    slow = tmp_path / 'slow-t3'
    slow.write_text('#!/bin/sh\n%s\necho []\n' % script)
    slow.chmod(0o755)
    projects = []
    for name in ('p1', 'p2', 'p3'):
        projects += ['--idle-project', name]
    result = gate('orc-triage-gate', '--state', orc.state, '--inbox', orc.inbox, '--inbox', orc.outbox,
                  '--t3-bin', slow, '--now', '2026-12-11T09:10:00+02:00', *projects, budget=10,
                  env={'HOME': str(orc.home)})
    assert runs(result) and 'budget' in result.stdout and 'fail open' in result.stdout, result.stdout


# Round 2, item 3: a malformed record or encoding fails open; [] stays a real "no threads".
@pytest.mark.parametrize('threads', [
    [{'garbled': True}],
    [{k: v for k, v in thread().items() if k != 'settled'}],
    [{k: v for k, v in thread().items() if k != 'updatedAt'}],
    [thread(updatedAt='not a time')],
    [thread(status=['running'])],
    [thread(settled='no')],
    [thread(), 7],
    b'\xff\xfe[]',
])
def test_orc_malformed_thread_listing_fails_open(orc, threads):
    orc('2026-12-11T09:00:00+02:00')
    result = orc('2026-12-11T09:10:00+02:00', threads)
    assert runs(result) and 'fail open' in result.stdout, result.stdout


def test_orc_empty_thread_listing_is_no_threads(orc):
    orc('2026-12-11T09:00:00+02:00')
    assert skips(orc('2026-12-11T09:10:00+02:00', []))


# Round 2, item 4: the triage task's own run thread never re-triggers the gate.
def test_orc_triage_thread_is_excluded_by_title(orc):
    exclude = ('--exclude-title', 'orc triage')
    orc('2026-12-11T09:00:00+02:00', extra=exclude)
    own = thread(threadId='triage-run', title='orc triage', updatedAt='2026-12-11T07:05:00.000Z')  # idle 55 min
    assert skips(orc('2026-12-11T10:00:00+02:00', [own], extra=exclude + ('--slots', '')))
    other = thread(threadId='lead', updatedAt='2026-12-11T07:05:00.000Z')
    result = orc('2026-12-11T10:00:00+02:00', [own, other], extra=exclude + ('--slots', ''))
    assert runs(result) and 'idle over 45 min: lead' in result.stdout and 'triage-run' not in result.stdout


def test_orc_exclude_title_is_exact(orc):
    exclude = ('--exclude-title', 'orc triage')
    orc('2026-12-11T09:00:00+02:00', extra=exclude)
    near = thread(title='orc triage follow-up', updatedAt='2026-12-11T07:05:00.000Z')
    assert runs(orc('2026-12-11T10:00:00+02:00', [near], extra=exclude + ('--slots', '')))


# Round 2, item 6: no watched inbox at all fails open once per baseline, not silently.
def test_orc_all_inboxes_missing_reports_once(orc):
    orc('2026-12-11T09:00:00+02:00')
    orc.inbox.unlink()
    result = orc('2026-12-11T09:10:00+02:00')
    assert runs(result) and 'no watched inbox exists' in result.stdout and 'fail open' in result.stdout
    assert skips(orc('2026-12-11T09:20:00+02:00')), 'reported once, not every tick'
    orc.inbox.write_text('back\n')
    assert skips(orc('2026-12-11T09:30:00+02:00')), 'a file with no addressed line is not mail'
    orc.inbox.unlink()
    assert runs(orc('2026-12-11T09:40:00+02:00')), 'vanishing again is reported again'


def test_orc_all_inboxes_missing_from_the_start(orc):
    orc.inbox.unlink()
    first = orc('2026-12-11T09:00:00+02:00')
    assert runs(first) and 'no watched inbox exists' in first.stdout
    assert skips(orc('2026-12-11T09:10:00+02:00'))


# skills-w6b: condition (a) passes only on pending addressed lines, with a ledger, repeat, carry and ack.

def ledger_items(orc):
    return json.loads(orc.ledger.read_text())['items']


def ack(orc, *args):
    """`orc-triage-gate --ack ...`, which exits 0 on success and 2 on a bad id (not a RUN/SKIP verdict)."""
    return subprocess.run([sys.executable, str(GATES / 'orc-triage-gate'), *map(str, args)],
                          capture_output=True, text=True, timeout=30,
                          env=dict(os.environ, TZ=TZ, HOME=str(orc.home)))


def test_orc_new_addressed_line_runs(orc):
    orc('2026-12-11T09:00:00+02:00')
    post(orc.inbox, 'skills-lead -> @orc - 09:05 IST - #1525 ready', 'SECRET BODY\n')
    result = orc('2026-12-11T09:10:00+02:00')
    assert runs(result) and '1 new @orc item(s)' in result.stdout and 'skills-lead' in result.stdout, result.stdout
    assert 'orc-inbox.md' in result.stdout and 'SECRET BODY' not in result.stdout


@pytest.mark.parametrize('heading', [
    'skills-lead -> @all - 09:05 IST MERGED #1515',          # addressed to everyone, not orc
    'weave-lead -> @skills-lead - 09:05 IST',                 # addressed to someone else
    'skills-lead 09:05 IST status, no address',               # not addressed
    'orc -> @orc - note to self',                             # orc writing to itself
])
def test_orc_unaddressed_or_other_lines_skip(orc, heading):
    orc('2026-12-11T09:00:00+02:00')
    post(orc.inbox, heading)
    with orc.inbox.open('a') as handle:
        handle.write('plain text that mentions @orc\n')
    assert skips(orc('2026-12-11T09:10:00+02:00')), heading


def test_orc_arrow_and_multi_addressee_lines_count(orc):
    orc('2026-12-11T09:00:00+02:00')
    post(orc.inbox, 'voicelayer-lead → @orc - 09:01')
    post(orc.inbox, 'weave-lead -> @skills-lead @orc - 09:02 claiming the turn')
    result = orc('2026-12-11T09:10:00+02:00')
    assert runs(result) and '2 new @orc item(s)' in result.stdout, result.stdout


def test_orc_answered_line_stops_passing(orc):
    orc('2026-12-11T09:00:00+02:00')
    post(orc.inbox, 'skills-lead -> @orc - 09:05 IST - question')
    post(orc.inbox, 'weave-lead -> @orc - 09:06 IST - question')
    assert runs(orc('2026-12-11T09:10:00+02:00'))
    post(orc.inbox, 'orc -> @skills-lead @weave-lead (09:15 Fri 11 Dec IST) @triage: handled', 'answer\n')
    assert skips(orc('2026-12-11T09:50:00+02:00')), 'both answered, nothing repeats'
    answered = [item['answered']['by'] for item in ledger_items(orc).values()]
    assert len(answered) == 2 and all(by.startswith('orc reply ') for by in answered)


def test_orc_reply_before_the_item_does_not_answer_it(orc):
    orc('2026-12-11T09:00:00+02:00')
    post(orc.inbox, 'orc -> @skills-lead (09:01) earlier answer')
    post(orc.inbox, 'skills-lead -> @orc - 09:05 IST - new question')
    assert runs(orc('2026-12-11T09:10:00+02:00'))
    result = orc('2026-12-11T09:45:00+02:00')
    assert runs(result) and 'still pending' in result.stdout, result.stdout


def test_orc_reply_to_another_poster_does_not_answer(orc):
    orc('2026-12-11T09:00:00+02:00')
    post(orc.inbox, 'skills-lead -> @orc - 09:05 IST - question')
    orc('2026-12-11T09:10:00+02:00')
    post(orc.inbox, 'orc -> @weave-lead (09:15) other thing')
    assert runs(orc('2026-12-11T09:45:00+02:00'))


def test_orc_pending_survives_restart_at_the_repeat_cadence(orc):
    """Every check is a fresh process: only the ledger on disk carries 'pending' between them."""
    orc('2026-12-11T09:00:00+02:00')
    post(orc.inbox, 'skills-lead -> @orc - 09:05 IST - question')
    assert runs(orc('2026-12-11T09:10:00+02:00'))
    assert skips(orc('2026-12-11T09:20:00+02:00')), 'pending, but passed 10 min ago'
    again = orc('2026-12-11T09:41:00+02:00')
    assert runs(again) and '1 @orc item(s) still pending over 30 min' in again.stdout, again.stdout
    assert skips(orc('2026-12-11T09:50:00+02:00')), 'the repeat clock restarted at 09:41'
    item, = ledger_items(orc).values()
    assert item['answered'] is None, 'a pass never answers anything'


def test_orc_repeat_minutes_flag(orc):
    orc('2026-12-11T09:00:00+02:00')
    post(orc.inbox, 'skills-lead -> @orc - 09:05 IST - question')
    orc('2026-12-11T09:10:00+02:00', extra=('--repeat-minutes', '10'))
    assert runs(orc('2026-12-11T09:21:00+02:00', extra=('--repeat-minutes', '10')))


def test_orc_heading_moved_to_rotated_file_keeps_its_id(orc):
    orc('2026-12-11T09:00:00+02:00')
    post(orc.outbox, 'skills-lead -> @orc - 09:05 IST - from the outbox')
    assert runs(orc('2026-12-11T09:10:00+02:00'))
    (item_id, _before), = ledger_items(orc).items()
    orc.outbox.rename(orc.outbox.with_name('orc-inbox.OUTBOX.sent-20261211T091500.md'))
    orc.outbox.write_text('')
    assert skips(orc('2026-12-11T09:20:00+02:00')), 'not new'
    (moved_id, after), = ledger_items(orc).items()
    assert moved_id == item_id and after['answered'] is None, 'same id, not answered'
    assert after['file'] == 'orc-inbox.OUTBOX.sent-20261211T091500.md'
    again = orc('2026-12-11T09:41:00+02:00')
    assert runs(again) and 'orc-inbox.OUTBOX.sent-20261211T091500.md' in again.stdout, again.stdout


def test_orc_ack_answers_an_item(orc):
    orc('2026-12-11T09:00:00+02:00')
    post(orc.inbox, 'skills-lead -> @orc - 09:06 fyi only, no reply needed')
    assert runs(orc('2026-12-11T09:10:00+02:00'))
    item_id, = ledger_items(orc)
    acked = ack(orc, '--ack', item_id[:12], '--now', '2026-12-11T09:12:00+02:00')
    assert acked.returncode == 0, acked.stderr
    assert acked.stdout.startswith('acked %s (skills-lead, orc-inbox.md)' % item_id[:12]), acked.stdout
    assert ledger_items(orc)[item_id]['answered']['by'] == 'ack'
    assert skips(orc('2026-12-11T09:50:00+02:00'))
    unknown = ack(orc, '--ack', 'deadbeefdead')
    assert unknown.returncode == 2 and 'no ledger item' in unknown.stderr


def test_orc_at_prefixed_poster_is_answered_by_a_reply(orc):
    """Real run finding: 176 live headings read `### @brainlayer-lead -> @orc`; orc replies `-> @brainlayer-lead`."""
    orc('2026-12-11T09:00:00+02:00')
    post(orc.inbox, '@brainlayer-lead -> @orc - 09:05 question')
    assert runs(orc('2026-12-11T09:10:00+02:00'))
    post(orc.inbox, 'orc -> @brainlayer-lead (09:15) handled')
    assert skips(orc('2026-12-11T09:50:00+02:00'))
    item, = ledger_items(orc).values()
    assert item['poster'] == 'brainlayer-lead' and item['answered']['by'].startswith('orc reply ')


def test_orc_baseline_marks_history_answered_once(orc):
    post(orc.inbox, 'tokenlayer-ratchet -> @orc - old report, orc never replied to this name')
    post(orc.inbox, 'skills-lead -> @orc - old question')
    done = ack(orc, '--baseline', '--inbox', orc.inbox, '--now', '2026-12-11T08:55:00+02:00')
    assert done.returncode == 0 and done.stdout.startswith('baseline: 2 pending @orc item(s) marked answered')
    assert all(item['answered']['by'] == 'baseline' for item in ledger_items(orc).values())
    orc('2026-12-11T09:00:00+02:00')
    assert skips(orc('2026-12-11T09:45:00+02:00')), 'history does not wake triage'
    post(orc.inbox, 'skills-lead -> @orc - 09:50 new after the baseline')
    result = orc('2026-12-11T09:55:00+02:00')
    assert runs(result) and '1 new @orc item(s)' in result.stdout, result.stdout


def test_orc_ledger_flag_and_atomic_file(orc, tmp_path):
    ledger = tmp_path / 'elsewhere' / 'ledger.json'
    orc('2026-12-11T09:00:00+02:00', extra=('--ledger', ledger))
    post(orc.inbox, 'skills-lead -> @orc - 09:05 IST - question')
    assert runs(orc('2026-12-11T09:10:00+02:00', extra=('--ledger', ledger)))
    assert len(json.loads(ledger.read_text())['items']) == 1 and not orc.ledger.exists()
    assert sorted(p.name for p in ledger.parent.iterdir()) == ['ledger.json', 'ledger.json.lock'], \
        'no temp file left behind; the lock file is kept'


def fake_ssh(tmp_path, payload=b'', exit_code=0, script=None):
    """Fake ssh: records its argv, prints the remote file, exits with exit_code."""
    remote = tmp_path / 'remote-outbox.md'
    remote.write_bytes(payload)
    calls = tmp_path / 'ssh-calls'
    binary = tmp_path / 'fake-ssh'
    body = script or 'cat "%s"\nexit %d' % (remote, exit_code)
    binary.write_text('#!/bin/sh\necho "$@" >> "%s"\n%s\n' % (calls, body))
    binary.chmod(0o755)
    return binary, remote, calls


@pytest.mark.parametrize('content', [b'{not json', b'\xff', b'[]', b'{"version": 1, "items": []}'])
def test_orc_corrupt_ledger_fails_open_and_is_never_reset(orc, tmp_path, content):
    ssh, _remote, calls = fake_ssh(tmp_path, b'### m1-lead -> @orc - x\n')
    orc('2026-12-11T09:00:00+02:00')
    orc.ledger.parent.mkdir(parents=True, exist_ok=True)
    orc.ledger.write_bytes(content)
    carry = ('--carry-from', 'm1:/remote/orc-inbox.OUTBOX.md', '--ssh-bin', ssh, '--carry-to', orc.inbox)
    for now in ('2026-12-11T09:10:00+02:00', '2026-12-11T09:20:00+02:00'):
        result = orc(now, extra=carry)
        assert runs(result) and 'orc-triage-ledger.json is' in result.stdout and 'fail open' in result.stdout
    assert orc.ledger.read_bytes() == content, 'the corrupt ledger is left for a human, never reset'
    assert not calls.exists(), 'no carry without a ledger to dedupe against'


def test_orc_unreadable_inbox_fails_open(orc):
    orc('2026-12-11T09:00:00+02:00')
    orc.inbox.chmod(0o000)
    try:
        result = orc('2026-12-11T09:10:00+02:00')
    finally:
        orc.inbox.chmod(0o600)
    assert runs(result) and 'inbox unreadable: orc-inbox.md' in result.stdout and 'fail open' in result.stdout


M1_OUTBOX = (b'### skills-lead -> @orc - 23:28 IST ack + P6b started\nSECRET M1 BODY\n\n'
             b'### skills-lead -> @all - 23:30 MERGED\nnot for orc\n\n'
             b'### skills-lead -> @orc - 23:40 IST second\nline two\n')


def test_orc_carry_appends_once_and_is_idempotent(orc, tmp_path):
    ssh, remote, calls = fake_ssh(tmp_path, M1_OUTBOX)
    carry = ('--carry-from', 'm1:/srv/m1/orc-inbox.OUTBOX.md', '--ssh-bin', ssh, '--carry-to', orc.inbox)
    orc('2026-12-11T09:00:00+02:00', extra=carry)
    text = orc.inbox.read_text()
    # The last block (23:40) has nothing after it yet: it waits one pass to prove it is complete.
    assert text.count('### skills-lead -> @orc') == 1 and '@all' not in text and 'SECRET M1 BODY' in text
    assert text.startswith('a\n'), 'appended, never rewritten'
    argv = calls.read_text().splitlines()[0].split()
    assert argv == ['-o', 'BatchMode=yes', '-o', 'ConnectTimeout=5', 'm1', 'cat', '/srv/m1/orc-inbox.OUTBOX.md']
    second = orc('2026-12-11T09:10:00+02:00', extra=carry)
    assert runs(second) and 'carried 1 block(s)' in second.stdout, second.stdout
    assert orc.inbox.read_text().count('### skills-lead -> @orc') == 2
    before = orc.inbox.read_bytes()
    third = orc('2026-12-11T09:20:00+02:00', extra=carry)
    assert skips(third) and orc.inbox.read_bytes() == before, third.stdout
    # The M1 rotates its OUTBOX and a re-read shows one old block again: still never appended twice.
    remote.write_bytes(M1_OUTBOX.split(b'\n\n')[0] + b'\n')
    assert skips(orc('2026-12-11T09:30:00+02:00', extra=carry)) and orc.inbox.read_bytes() == before


def test_orc_carry_reasons_name_ids_not_bodies(orc, tmp_path):
    ssh, _remote, _calls = fake_ssh(tmp_path, M1_OUTBOX + b'### skills-lead -> @all - 23:50 trailer\n')
    orc('2026-12-11T09:00:00+02:00')
    result = orc('2026-12-11T09:10:00+02:00',
                 extra=('--carry-from', 'm1:/srv/m1/orc-inbox.OUTBOX.md', '--ssh-bin', ssh, '--carry-to', orc.inbox))
    assert runs(result) and 'carried 2 block(s) from m1:orc-inbox.OUTBOX.md' in result.stdout, result.stdout
    assert '2 new @orc item(s)' in result.stdout
    assert 'SECRET M1 BODY' not in result.stdout and 'P6b' not in result.stdout


def test_orc_carry_skips_a_block_already_in_the_inbox(orc, tmp_path):
    """The fallback path (the M1 appends to the M4 inbox itself) must not be doubled by the pull."""
    ssh, _remote, _calls = fake_ssh(tmp_path, M1_OUTBOX)
    post(orc.inbox, 'skills-lead -> @orc - 23:28 IST ack + P6b started', 'SECRET M1 BODY\n')
    orc('2026-12-11T09:00:00+02:00', extra=('--carry-from', 'm1:/x/o.md', '--ssh-bin', ssh, '--carry-to', orc.inbox))
    assert orc.inbox.read_text().count('23:28 IST ack') == 1


def test_orc_unreachable_host_passes_at_the_cadence_only(orc, tmp_path):
    ssh, _remote, _calls = fake_ssh(tmp_path, exit_code=255)
    carry = ('--carry-from', 'm1:/srv/m1/orc-inbox.OUTBOX.md', '--ssh-bin', ssh, '--carry-to', orc.inbox)
    orc('2026-12-11T09:00:00+02:00')
    first = orc('2026-12-11T09:10:00+02:00', extra=carry)
    assert runs(first) and 'carry from m1:orc-inbox.OUTBOX.md failed (ssh exited 255)' in first.stdout, first.stdout
    assert skips(orc('2026-12-11T09:20:00+02:00', extra=carry)), 'not every run'
    assert runs(orc('2026-12-11T09:41:00+02:00', extra=carry)), 'again at the repeat cadence'


def test_orc_hung_ssh_fails_open_inside_the_carry_budget(orc, tmp_path):
    ssh, _remote, _calls = fake_ssh(tmp_path, script='exec sleep 30')
    orc('2026-12-11T09:00:00+02:00')
    result = gate('orc-triage-gate', '--state', orc.state, '--inbox', orc.inbox, '--no-idle',
                  '--carry-from', 'm1:/x/o.md', '--ssh-bin', ssh, '--carry-to', orc.inbox,
                  '--now', '2026-12-11T09:10:00+02:00', env={'HOME': str(orc.home)}, budget=15)
    assert runs(result) and 'carry budget' in result.stdout and 'fail open' in result.stdout, result.stdout


def test_orc_digest_slot_still_passes_with_nothing_pending(orc):
    orc('2026-12-11T09:00:00+02:00')
    post(orc.inbox, 'skills-lead -> @all - 09:05 not for orc')
    result = orc('2026-12-11T10:30:00+02:00')
    assert runs(result) and 'digest slot' in result.stdout and '@orc item' not in result.stdout


# skills-w6b round 2 (Codex r1 B1-B3): stable reply order, one ledger transaction, complete blocks only.

def gate_argv(orc, now, *extra, idle=False):
    t3 = () if idle else ('--no-idle',)
    return [sys.executable, str(GATES / 'orc-triage-gate'), '--state', str(orc.state), '--inbox', str(orc.inbox),
            '--inbox', str(orc.outbox), '--slots', '', '--now', now, *t3, *map(str, extra)]


def gate_env(orc):
    return dict(os.environ, TZ=TZ, HOME=str(orc.home))


def wait_for(path, seconds=5):
    end = time.monotonic() + seconds
    while not path.exists():
        assert time.monotonic() < end, 'latch %s never appeared' % path.name
        time.sleep(0.01)


def latch_script(tmp_path, name, ready, release, output):
    """A fake binary that touches `ready`, then blocks until `release` exists (5 s cap), then prints output."""
    binary = tmp_path / name
    binary.write_text('#!%s\nimport time\nfrom pathlib import Path\nPath(%r).touch()\nend = time.monotonic() + 5\n'
                      'while not Path(%r).exists() and time.monotonic() < end:\n    time.sleep(0.01)\n'
                      'print(%r, end="")\n' % (sys.executable, str(ready), str(release), output))
    binary.chmod(0o755)
    return binary


def test_orc_unrelated_append_never_answers_across_files(orc):
    """B1: a reply in one file and a question in another, first seen together, stay unordered for good."""
    orc.outbox.write_text('### orc -> @worker - 08:00 old reply\n')
    post(orc.inbox, 'worker -> @orc - 08:30 new unanswered question')
    os.utime(str(orc.outbox), (100, 100))
    os.utime(str(orc.inbox), (200, 200))
    first = orc('2026-12-11T09:00:00+02:00', extra=('--no-idle',))
    assert runs(first) and '1 new @orc item(s)' in first.stdout, first.stdout
    post(orc.outbox, 'other -> @all - unrelated status note')
    os.utime(str(orc.outbox), (300, 300))
    again = orc('2026-12-11T09:31:00+02:00', extra=('--no-idle',))
    assert runs(again) and 'still pending' in again.stdout, again.stdout
    item, = ledger_items(orc).values()
    assert item['answered'] is None


@pytest.mark.parametrize('reply_newer', [False, True])
def test_orc_archive_order_is_ambiguous(orc, reply_newer):
    """B1: archives found in one scan have no trustworthy order (rotation renames, mtimes move)."""
    reply = orc.outbox.with_name('orc-inbox.OUTBOX.sent-20261211T0800.md')
    question = orc.outbox.with_name('orc-inbox.OUTBOX.sent-20261211T0900.md')
    reply.write_text('### orc -> @worker - reply\n')
    question.write_text('### worker -> @orc - question\n')
    os.utime(str(reply), (300, 300) if reply_newer else (100, 100))
    os.utime(str(question), (200, 200))
    first = orc('2026-12-11T09:00:00+02:00', extra=('--no-idle',))
    assert runs(first) and '1 new @orc item(s)' in first.stdout, first.stdout
    assert skips(orc('2026-12-11T09:10:00+02:00', extra=('--no-idle',)))
    assert runs(orc('2026-12-11T09:31:00+02:00', extra=('--no-idle',))), 'still pending at the repeat cadence'
    item, = ledger_items(orc).values()
    assert item['answered'] is None


def test_orc_same_file_later_reply_answers_in_the_first_scan(orc):
    post(orc.inbox, 'worker -> @orc - question')
    post(orc.inbox, 'orc -> @worker - answer below it')
    orc('2026-12-11T09:00:00+02:00', extra=('--no-idle',))
    item, = ledger_items(orc).values()
    assert item['answered']['by'].startswith('orc reply ')


def test_orc_stored_answer_is_never_rederived(orc):
    orc('2026-12-11T09:00:00+02:00', extra=('--no-idle',))
    post(orc.outbox, 'worker -> @orc - question')
    assert runs(orc('2026-12-11T09:10:00+02:00', extra=('--no-idle',)))
    post(orc.inbox, 'orc -> @worker - later answer')
    assert skips(orc('2026-12-11T09:20:00+02:00', extra=('--no-idle',)))
    answered = ledger_items(orc)
    orc.outbox.rename(orc.outbox.with_name('orc-inbox.OUTBOX.sent-20261211T0930.md'))
    os.utime(str(orc.inbox), (100, 100))
    assert skips(orc('2026-12-11T09:50:00+02:00', extra=('--no-idle',)))
    after = ledger_items(orc)
    assert [i['answered'] for i in after.values()] == [i['answered'] for i in answered.values()]


def test_orc_parallel_carries_append_once(orc, tmp_path):
    """B2: two checks that both read the target before either ssh returns must not both append."""
    barrier = tmp_path / 'barrier'
    barrier.mkdir()
    ssh = tmp_path / 'barrier-ssh'
    ssh.write_text('#!%s\nimport os, time\nfrom pathlib import Path\nd = Path(%r)\n'
                   '(d / ("ready-%%d" %% os.getpid())).touch()\nend = time.monotonic() + 2\n'
                   'while len(list(d.glob("ready-*"))) < 2 and time.monotonic() < end:\n    time.sleep(0.01)\n'
                   'print("### worker -> @orc - concurrent block\\nbody\\n### worker -> @all - next")\n'
                   % (sys.executable, str(barrier)))
    ssh.chmod(0o755)
    carry = ('--carry-from', 'm1:/remote/outbox.md', '--ssh-bin', ssh, '--carry-to', orc.inbox)
    argv = gate_argv(orc, '2026-12-11T09:00:00+02:00', *carry)
    checks = [subprocess.Popen(argv, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, env=gate_env(orc))
              for _ in range(2)]
    for check in checks:
        out, err = check.communicate(timeout=30)
        assert check.returncode in (0, 1), out + err
    assert orc.inbox.read_text().count('### worker -> @orc - concurrent block') == 1


def test_orc_ack_during_the_idle_listing_is_kept(orc, tmp_path):
    """B2: a check paused in `t3 thread list` must not save a stale ledger over a concurrent --ack."""
    post(orc.inbox, 'worker -> @orc - ack race')
    assert runs(orc('2026-12-11T09:00:00+02:00', extra=('--no-idle',)))
    item_id, = ledger_items(orc)
    ready, release = tmp_path / 't3-ready', tmp_path / 't3-release'
    t3 = latch_script(tmp_path, 'latch-t3', ready, release, '[]')
    check = subprocess.Popen(gate_argv(orc, '2026-12-11T09:31:00+02:00', '--t3-bin', t3, idle=True),
                             stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, env=gate_env(orc))
    wait_for(ready)
    acked = ack(orc, '--ack', item_id, '--now', '2026-12-11T09:31:00+02:00')
    release.touch()
    out, err = check.communicate(timeout=30)
    assert acked.returncode == 0, acked.stdout + acked.stderr
    assert check.returncode in (0, 1), out + err
    assert ledger_items(orc)[item_id]['answered']['by'] == 'ack'


def test_orc_ack_during_a_carry_is_kept(orc, tmp_path):
    """B2: an --ack that arrives while a check holds the ledger (carrying) lands after it, not under it."""
    post(orc.inbox, 'worker -> @orc - ack race')
    assert runs(orc('2026-12-11T09:00:00+02:00', extra=('--no-idle',)))
    item_id, = ledger_items(orc)
    ready, release = tmp_path / 'ssh-ready', tmp_path / 'ssh-release'
    ssh = latch_script(tmp_path, 'latch-ssh', ready, release,
                       '### m1-lead -> @orc - carried\nbody\n### m1-lead -> @all - next\n')
    carry = ('--carry-from', 'm1:/remote/outbox.md', '--ssh-bin', ssh, '--carry-to', orc.inbox)
    check = subprocess.Popen(gate_argv(orc, '2026-12-11T09:05:00+02:00', *carry),
                             stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, env=gate_env(orc))
    wait_for(ready)
    acker = subprocess.Popen([sys.executable, str(GATES / 'orc-triage-gate'), '--ack', item_id,
                              '--now', '2026-12-11T09:05:00+02:00'],
                             stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, env=gate_env(orc))
    try:
        # Without the ledger lock the ack finishes at once, under the paused check. With it, the
        # ack waits for the check, so release the check after 2 s at most.
        acker.wait(timeout=2)
    except subprocess.TimeoutExpired:
        pass
    release.touch()
    out, err = check.communicate(timeout=30)
    ack_out, ack_err = acker.communicate(timeout=30)
    assert acker.returncode == 0, ack_out + ack_err
    assert check.returncode == 0 and out.startswith('RUN: '), out + err
    items = ledger_items(orc)
    assert items[item_id]['answered']['by'] == 'ack'
    assert len(items) == 2 and '### m1-lead -> @orc - carried' in orc.inbox.read_text()


def hold_lock(orc):
    orc.ledger.parent.mkdir(parents=True, exist_ok=True)
    handle = open(str(orc.ledger) + '.lock', 'a')
    fcntl.flock(handle.fileno(), fcntl.LOCK_EX)
    return handle


def test_orc_busy_ledger_fails_open_without_carry_or_save(orc, tmp_path):
    ssh, _remote, calls = fake_ssh(tmp_path, b'### m1-lead -> @orc - x\nbody\n### m1-lead -> @all - y\n')
    post(orc.inbox, 'worker -> @orc - question')
    assert runs(orc('2026-12-11T09:00:00+02:00', extra=('--no-idle',)))
    before = orc.ledger.read_bytes()
    holder = hold_lock(orc)
    try:
        result = orc('2026-12-11T09:05:00+02:00', extra=(
            '--no-idle', '--lock-seconds', '0.3', '--carry-from', 'm1:/x/o.md', '--ssh-bin', ssh, '--carry-to', orc.inbox))
        acked = ack(orc, '--ack', next(iter(json.loads(before)['items'])), '--lock-seconds', '0.3')
        based = ack(orc, '--baseline', '--inbox', orc.inbox, '--lock-seconds', '0.3')
    finally:
        holder.close()
    assert runs(result) and 'busy' in result.stdout and 'fail open' in result.stdout, result.stdout
    assert orc.ledger.read_bytes() == before and not calls.exists()
    assert acked.returncode == 2 and 'busy' in acked.stderr, acked.stderr
    assert based.returncode == 2 and 'busy' in based.stderr, based.stderr


GROWING = '### worker -> @orc - growing post\nfirst body fragment'


def carry_args(ssh, orc):
    return ('--no-idle', '--carry-from', 'm1:/remote/outbox.md', '--ssh-bin', ssh, '--carry-to', orc.inbox)


def test_orc_growing_post_is_carried_only_when_complete(orc, tmp_path):
    """B3: a successful cat can catch the last block mid-append; it is carried only once it is stable."""
    ssh, remote, _calls = fake_ssh(tmp_path, GROWING.encode())
    orc('2026-12-11T09:00:00+02:00', extra=carry_args(ssh, orc))
    assert 'growing post' not in orc.inbox.read_text(), 'an unterminated last block is not carried'
    remote.write_bytes((GROWING + '; FINAL REQUIRED DETAILS\n').encode())
    orc('2026-12-11T09:10:00+02:00', extra=carry_args(ssh, orc))
    assert 'growing post' not in orc.inbox.read_text(), 'changed since the last pass: not stable yet'
    third = orc('2026-12-11T09:20:00+02:00', extra=carry_args(ssh, orc))
    assert runs(third) and 'carried 1 block(s)' in third.stdout, third.stdout
    text = orc.inbox.read_text()
    assert text.count('### worker -> @orc - growing post') == 1
    assert 'first body fragment; FINAL REQUIRED DETAILS\n' in text
    assert skips(orc('2026-12-11T09:30:00+02:00', extra=carry_args(ssh, orc)))


def test_orc_stable_last_block_is_carried_on_the_second_pass(orc, tmp_path):
    ssh, _remote, _calls = fake_ssh(tmp_path, b'### worker -> @orc - complete tail\nbody\n')
    orc('2026-12-11T09:00:00+02:00', extra=carry_args(ssh, orc))
    assert 'complete tail' not in orc.inbox.read_text()
    second = orc('2026-12-11T09:10:00+02:00', extra=carry_args(ssh, orc))
    assert runs(second) and 'carried 1 block(s)' in second.stdout and '1 new @orc item(s)' in second.stdout
    before = orc.inbox.read_bytes()
    assert skips(orc('2026-12-11T09:20:00+02:00', extra=carry_args(ssh, orc)))
    assert orc.inbox.read_bytes() == before


def rotate_pending_post(orc, tmp_path, payload):
    ssh, remote, _calls = fake_ssh(tmp_path, payload)
    args = carry_args(ssh, orc)
    before = orc.inbox.read_bytes()
    orc('2026-12-11T09:00:00+02:00', extra=args)
    source = 'm1:/remote/outbox.md'
    pending = json.loads(orc.ledger.read_text())['pending_tail'][source]
    archive = remote.rename(tmp_path / 'outbox.sent-1')
    remote.touch()
    notice = orc('2026-12-11T09:10:00+02:00', extra=args)
    assert runs(notice) and 'unresolved tail' in notice.stdout, 'rotation lost pending notice: ' + notice.stdout
    assert 'm1:outbox.md' in notice.stdout and pending['id'][:12] in notice.stdout
    assert 'archive' in notice.stdout and 'first body fragment' not in notice.stdout
    assert skips(orc('2026-12-11T09:20:00+02:00', extra=args))
    reminder = orc('2026-12-11T09:40:00+02:00', extra=args)
    assert runs(reminder) and 'unresolved tail' in reminder.stdout
    retained = json.loads(orc.ledger.read_text())['pending_tail'][source]
    assert pending.items() <= retained.items(), 'rotation lost recovery evidence'
    assert orc.inbox.read_bytes() == before
    archive.rename(remote)
    return args


def test_orc_rotated_tail_recovers_once(orc, tmp_path):
    args = rotate_pending_post(orc, tmp_path, (GROWING + '\n').encode())
    recovered = orc('2026-12-11T09:50:00+02:00', extra=args)
    assert runs(recovered) and 'carried 1 block(s)' in recovered.stdout
    assert skips(orc('2026-12-11T09:55:00+02:00', extra=args))
    assert orc.inbox.read_text().count(GROWING) == 1
    assert not json.loads(orc.ledger.read_text())['pending_tail']


def test_orc_rotated_fragment_stays_pending(orc, tmp_path):
    args = rotate_pending_post(orc, tmp_path, GROWING.encode())
    orc('2026-12-11T09:50:00+02:00', extra=args)
    assert 'growing post' not in orc.inbox.read_text()
    assert 'm1:/remote/outbox.md' in json.loads(orc.ledger.read_text())['pending_tail']


def test_orc_changed_carried_block_appends_one_update(orc, tmp_path):
    """B3: a carried block whose body later grows is appended once more, marked, never rewritten."""
    ssh, remote, _calls = fake_ssh(tmp_path, b'### worker -> @orc - post\npart one\n### worker -> @all - next\n')
    orc('2026-12-11T09:00:00+02:00', extra=carry_args(ssh, orc))
    first_copy = orc.inbox.read_text()
    assert first_copy.count('### worker -> @orc - post') == 1
    remote.write_bytes(b'### worker -> @orc - post\npart one\npart two\n### worker -> @all - next\n')
    update = orc('2026-12-11T09:10:00+02:00', extra=carry_args(ssh, orc))
    text = orc.inbox.read_text()
    assert text.startswith(first_copy), 'appended, never rewritten'
    added = text[len(first_copy):]
    assert added.count('(update of ') == 1 and 'part one\npart two\n' in added, added
    assert runs(update) and '1 new @orc item(s)' in update.stdout, update.stdout
    assert skips(orc('2026-12-11T09:20:00+02:00', extra=carry_args(ssh, orc)))
    assert orc.inbox.read_text() == text


def test_orc_incomplete_copy_in_the_target_is_not_complete(orc, tmp_path):
    """B3: the target-heading shortcut needs the same content, not just the same heading."""
    orc.inbox.write_text('a\n### worker -> @orc - post\nfirst fragm')
    ssh, _remote, _calls = fake_ssh(tmp_path, b'### worker -> @orc - post\nfirst fragment, then the rest\n'
                                              b'### worker -> @all - next\n')
    orc('2026-12-11T09:00:00+02:00', extra=carry_args(ssh, orc))
    assert 'first fragment, then the rest' in orc.inbox.read_text()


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


# Round 2, item 5: BrainLayer's own rule, the LAST successful receipt in log order.
def test_backup_newer_unverified_receipt_alarms(backup):
    """Claude r1 B2 / P3: a 20 h good backup, then a newer one whose Drive MD5 is false."""
    good = receipt(snapshot_created_at='2026-12-10T16:00:00+00:00')
    revoked = receipt(snapshot_created_at='2026-12-11T01:17:00+00:00', drive_md5_match=False)
    result = backup('2026-12-11T12:00:00+00:00', [good, revoked])
    assert runs(result) and 'MD5' in result.stdout, result.stdout


@pytest.mark.parametrize('md5', [None, 'yes', 0])
def test_backup_md5_present_and_not_true_is_unverified(backup, md5):
    result = backup('2026-12-11T12:00:00+00:00', [receipt(drive_md5_match=md5)])
    assert runs(result) and 'MD5' in result.stdout, result.stdout


def test_backup_md5_absent_counts_as_verified(backup):
    fresh = receipt()
    del fresh['drive_md5_match']
    assert skips(backup('2026-12-11T12:00:00+00:00', [fresh]))


def test_backup_last_in_log_order_wins(backup):
    newer_first = receipt(snapshot_created_at='2026-12-11T01:17:00+00:00')
    older_last = receipt(snapshot_created_at='2026-12-09T01:17:00+00:00')
    result = backup('2026-12-11T12:00:00+00:00', [newer_first, older_last])
    assert runs(result) and '2026-12-09T01:17:00+00:00' in result.stdout, result.stdout


@pytest.mark.parametrize('bad', [
    dict(error_type='BackupAlreadyRunningError'),
    dict(drive_file=dict(name='')),
    dict(drive_file=dict(name=7)),
])
def test_backup_skips_receipts_brainlayer_skips(backup, bad):
    good = receipt()
    ignored = receipt(snapshot_created_at='2026-12-09T01:17:00+00:00', **bad)
    assert skips(backup('2026-12-11T12:00:00+00:00', [good, ignored]))


# Round 2, item 1 for this gate: a corrupt or future-dated state cannot suppress the alarm.
@pytest.mark.parametrize('label, state', [
    ('not UTF-8', b'\xff'),
    ('in the future', {'version': 1, 'last_pass_at': '2027-12-01T00:00:00+00:00', 'alarm_key': 'none'}),
    ('no valid last_pass_at', {'version': 1, 'alarm_key': 'none'}),
    ('field alarm_key', {'version': 1, 'last_pass_at': '2026-12-11T11:00:00+00:00', 'alarm_key': 3}),
])
def test_backup_bad_state_still_alarms(backup, label, state):
    write_state(backup.state, state)
    result = backup('2026-12-11T12:00:00+00:00', [])
    assert runs(result) and label in result.stdout, result.stdout
    assert json.loads(backup.state.read_text())['alarm_key'] == 'none'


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
