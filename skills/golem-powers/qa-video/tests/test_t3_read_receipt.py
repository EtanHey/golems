"""T3-state receipts: only what the script fetches from T3 can earn a read.

Fixtures copy the shape of real `t3 thread show --json` output and real
t3_thread_read activity pages (qa-8m89, 2026-12-21). `FakeT3` stands for an
authoritative T3 read that returns activity and delivered attachments; the
production `CliT3` returns neither, so it must end DELIVERY_UNVERIFIED.
No provider session file exists anywhere in these tests.
"""
from image_fixture import PNG
import copy
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import re
import subprocess
import sys
from types import SimpleNamespace

import pytest

SCRIPTS = Path(__file__).resolve().parents[1]/'scripts'
spec = importlib.util.spec_from_file_location('receipt', SCRIPTS/'t3-read-receipt.py')
receipt = importlib.util.module_from_spec(spec)
spec.loader.exec_module(receipt)
MODEL = 'claude-sonnet-5-5'
ENV = '11111111-2222-3333-4444-555555555555'
MESSAGE = 'message:mcp:attachments:' + 'ab'*32
SHA = hashlib.sha256(PNG).hexdigest()


@pytest.fixture(autouse=True)
def trusted_parent(tmp_path, monkeypatch):
    monkeypatch.setenv('T3CODE_THREAD_ID', 'parent')
    monkeypatch.setattr(Path, 'home', classmethod(lambda cls: tmp_path/'home'))


class FakeT3:
    """An authoritative T3 read, backed by <tmp>/t3.json so tests can change T3 state."""

    def __init__(self, tmp_path):
        self.path = tmp_path/'t3.json'

    def state(self):
        return json.loads(self.path.read_text())

    def thread(self, thread_id):
        return copy.deepcopy(self.state()['threads'][thread_id])

    def activity(self, thread_id):
        return self.state()['activity'].get(thread_id)

    def delivered(self, thread_id, message_id):
        return self.state()['delivered'].get(f'{thread_id} {message_id}')


def edit_t3(tmp_path, change):
    state = json.loads((tmp_path/'t3.json').read_text())
    change(state)
    (tmp_path/'t3.json').write_text(json.dumps(state))


def child_state(window, child='child', run='r', ready_run='r0', message=MESSAGE, worktree='/isolated-reader',
                answer=None, findings=None):
    ids = [i['image_id'] for i in window['images']]
    task = f'You are a visual gatherer for {window["window_id"]}. Use no tools. Reply READY FOR ATTACHMENT.'
    prompt = f'Window {window["window_id"]}. {len(ids)} images attached, in this order:\n' + '\n'.join(
        f'{n}. {i} pts_s={n}.000' for n, i in enumerate(ids, 1))
    if answer is None:
        answer = json.dumps({'images': [{'id': i, 'finding': (findings or {}).get(i, 'blue rectangle')} for i in ids]})
    thread = {'threadId': child, 'projectId': 'project', 'parentThreadId': 'parent',
              'relationshipToParent': 'subagent', 'latestRunId': run, 'status': 'completed', 'activeRunId': None,
              'model': MODEL, 'providerInstanceId': 'claudeAgent', 'worktreePath': worktree,
              'link': f'https://app.t3.codes/threads/{ENV}/{child}', 'runCount': 2, 'itemCount': 7,
              'createdAt': '2099-01-01T00:00:00Z', 'updatedAt': '2099-01-01T00:00:09Z'}
    messages = [{'runId': ready_run, 'role': 'user', 'text': task},
                {'runId': ready_run, 'role': 'assistant', 'text': 'READY FOR ATTACHMENT'},
                {'runId': run, 'role': 'user', 'text': prompt},
                {'runId': run, 'role': 'assistant', 'text': answer}]
    prep = {'runId': ready_run, 'type': 'command_execution',
            'itemId': 'turn-item:provider:claudeAgent:native-item:workspace-preparation%3A' + ready_run,
            'title': 'Workspace ready', 'text': '$ Preparing workspace\nWorkspace preparation completed.',
            'status': 'completed', 'messageId': None, 'createdBy': None, 'creationSource': None,
            'textTruncated': False}
    items = [{'runId': ready_run, 'messageId': 'task', 'type': 'user_message', 'text': task}, prep,
             {'runId': ready_run, 'type': 'assistant_message', 'text': 'READY FOR ATTACHMENT'},
             {'runId': ready_run, 'type': 'checkpoint', 'text': '[]'},
             {'runId': run, 'messageId': message, 'type': 'user_message', 'text': prompt},
             {'runId': run, 'type': 'assistant_message', 'text': answer},
             {'runId': run, 'type': 'checkpoint', 'text': '[]'}]
    common = {'status': 'completed', 'model': MODEL, 'executedModel': MODEL, 'providerInstanceId': 'claudeAgent'}
    activity = {'thread': copy.deepcopy(thread), 'items': items, 'hasMore': False,
                'recentRuns': [{**common, 'runId': run, 'requestedAt': '2099-01-01T00:00:05Z',
                                'completedAt': '2099-01-01T00:00:08Z'},
                               {**common, 'runId': ready_run, 'requestedAt': '2099-01-01T00:00:01Z',
                                'completedAt': '2099-01-01T00:00:02Z'}]}
    delivered = [{'mimeType': 'image/png', 'sizeBytes': Path(i['upload']).stat().st_size, 'sha256': i['sha256']}
                 for i in window['images']]
    return {'thread': thread, 'messages': messages, 'error': None}, activity, delivered


def fixture(tmp_path, images=1, name='w01'):
    paths = []
    for n in range(images):
        path = tmp_path/f'frame{n}.png'
        path.write_bytes(PNG + bytes([n]) if n else PNG)
        paths.append(path)
    receipt.policy.begin(tmp_path)
    receipt.policy.admit(tmp_path, paths)
    window = receipt.policy.mint_window(tmp_path, name, paths)
    child, activity, delivered = child_state(window)
    parent = {'thread': {'threadId': 'parent', 'projectId': 'project',
                         'link': f'https://app.t3.codes/threads/{ENV}/parent'}, 'messages': [], 'error': None}
    (tmp_path/'t3.json').write_text(json.dumps({
        'threads': {'child': child, 'parent': parent}, 'activity': {'child': activity},
        'delivered': {f'child {MESSAGE}': delivered}}))
    return window


def send_notes(tmp_path, window, findings=None, child='child', run='r', message=MESSAGE, folder=None):
    """The judge's own notes: they only name the child, run and message."""
    folder = folder or tmp_path
    folder.mkdir(parents=True, exist_ok=True)
    send = {'threadId': child, 'runId': run, 'messageId': message,
            'attachments': [{'image_id': i['image_id'], 'image': i['image'], 'sha256': i['sha256']}
                            for i in window['images']]}
    (folder/'send.json').write_text(json.dumps(send))
    (folder/'findings.json').write_text(json.dumps(
        findings or {i['image_id']: 'blue rectangle' for i in window['images']}))
    return folder/'send.json', folder/'findings.json'


def record(tmp_path, window, *, t3=None, **notes):
    send, findings = send_notes(tmp_path, window, **notes)
    return receipt.record(tmp_path, window['window'], send, findings, t3=t3 or FakeT3(tmp_path))


def check(tmp_path, t3=None):
    return receipt.policy.check(tmp_path, '/absent', t3=t3 or FakeT3(tmp_path))


# ---------------------------------------------------------------------------
# Interface: the new command shape and an accepted authoritative read.

def test_gatherer_contract_example_passes_receipt_parser(tmp_path):
    contract = (SCRIPTS.parent/'agents/visual-gatherer.md').read_text()
    example = re.search(r'`(\{"images":.*?\})`', contract)
    assert example and 'JSON only' in contract, 'gatherer must specify a JSON-only reply'
    assert 'no footer' in contract and 'read N/M' not in contract
    window = fixture(tmp_path)
    image_id = window['images'][0]['image_id']
    answer = example[1].replace('<opaque image id>', image_id).replace('visible facts or NOT DETERMINED', 'blue rectangle')
    child, _, _ = child_state(window, answer=answer)
    edit_t3(tmp_path, lambda s: s['threads'].update(child=child))
    edit_t3(tmp_path, lambda s: s['activity']['child']['items'][5].update(text=answer))
    assert json.loads(record(tmp_path, window).read_text())['read_count'] == 1


def test_authoritative_t3_read_earns_a_receipt_and_saves_the_scripts_own_read(tmp_path):
    window = fixture(tmp_path)
    path = record(tmp_path, window)
    row = json.loads(path.read_text())
    image = window['images'][0]['image']
    assert row['read_count'] == 1 and row['image_sha256'] == {image: SHA} and row['window'] == 'w01'
    saved = json.loads((tmp_path/'t3-state.json').read_text())
    assert saved == FakeT3(tmp_path).thread('child') == row['source_thread']
    assert not (tmp_path/'home').exists()
    ledger = check(tmp_path)
    assert ledger['verified_reads'] == 1 and ledger['windows'][0]['status'] == 'verified'


# ---------------------------------------------------------------------------
# Behaviour 1: delivery must come from T3, never from the judge's notes.

def fake_cli(monkeypatch, outputs):
    """Drive the production CliT3 with canned `t3 thread show` results."""
    def run(argv, **kwargs):
        value = outputs[argv[3]]
        if isinstance(value, BaseException):
            raise value
        if isinstance(value, tuple):
            return SimpleNamespace(returncode=value[0], stdout=value[1], stderr='')
        return SimpleNamespace(returncode=0, stdout=json.dumps(value), stderr='')
    monkeypatch.setattr(receipt.subprocess, 'run', run)


def test_t3_cli_alone_cannot_verify_delivery_and_earns_no_read(tmp_path, monkeypatch):
    window = fixture(tmp_path)
    fake = FakeT3(tmp_path)
    fake_cli(monkeypatch, {'child': fake.thread('child'), 'parent': fake.thread('parent')})
    with pytest.raises(ValueError, match="DELIVERY_UNVERIFIED: .*thread activity.*attachment message's attachments"):
        record(tmp_path, window, t3=receipt.CliT3())
    assert not (tmp_path/'helper-receipts').exists()
    # The script's own CLI read is still saved for the record.
    assert json.loads((tmp_path/'t3-state.json').read_text()) == fake.thread('child')
    with pytest.raises(ValueError, match='no frames were read'): check(tmp_path, receipt.CliT3())


def test_swapped_notes_cannot_move_a_read_to_other_stills(tmp_path):
    """Codex r1 #1: the judge swaps two paths with their hashes in its own notes."""
    window = fixture(tmp_path, images=2)
    send, findings = send_notes(tmp_path, window)
    notes = json.loads(send.read_text())
    a, b = notes['attachments']
    a['image'], b['image'], a['sha256'], b['sha256'] = b['image'], a['image'], b['sha256'], a['sha256']
    send.write_text(json.dumps(notes))
    row = json.loads(receipt.record(tmp_path, 'w01', send, findings, t3=FakeT3(tmp_path)).read_text())
    # The mapping comes from the minted window and T3's delivery, never the notes.
    assert row['image_sha256'] == {i['image']: i['sha256'] for i in window['images']}


def test_t3_delivering_the_stills_in_another_order_is_refused(tmp_path):
    window = fixture(tmp_path, images=2)
    edit_t3(tmp_path, lambda s: s['delivered'][f'child {MESSAGE}'].reverse())
    with pytest.raises(ValueError, match='differs from the admitted image at its position'):
        record(tmp_path, window)


@pytest.mark.parametrize('mutation', ['count', 'sha', 'size', 'mime'])
def test_delivered_attachments_must_be_the_admitted_bytes(tmp_path, mutation):
    window = fixture(tmp_path)
    def change(state):
        delivered = state['delivered'][f'child {MESSAGE}']
        if mutation == 'count': delivered.append(dict(delivered[0]))
        if mutation == 'sha': delivered[0]['sha256'] = '0'*64
        if mutation == 'size': delivered[0]['sizeBytes'] += 1
        if mutation == 'mime': delivered[0]['mimeType'] = 'image/jpeg'
    edit_t3(tmp_path, change)
    with pytest.raises(ValueError, match='delivered'): record(tmp_path, window)


# Behaviour 2: no local fallback; every T3 failure fails closed.

@pytest.mark.parametrize('failure', ['missing_cli', 'timeout', 'exit_code', 'exit_code_with_json', 'bad_json',
                                     'error_response', 'missing_keys'])
def test_t3_cli_failures_fail_closed_as_unavailable(tmp_path, monkeypatch, failure):
    window = fixture(tmp_path)
    child = FakeT3(tmp_path).thread('child')
    value = {'missing_cli': FileNotFoundError('t3'), 'timeout': subprocess.TimeoutExpired(['t3'], 30),
             'exit_code': (1, ''), 'exit_code_with_json': (1, json.dumps(child)), 'bad_json': (0, '{not json'),
             'error_response': {**child, 'error': 'run failed'},
             'missing_keys': {**child, 'messages': [{'role': 'user'}]}}[failure]
    fake_cli(monkeypatch, {'child': value, 'parent': FakeT3(tmp_path).thread('parent')})
    with pytest.raises(ValueError, match='T3_UNAVAILABLE'):
        record(tmp_path, window, t3=receipt.CliT3())


def child_env(tmp_path):
    """A minimal allow-listed environment; never the parent's (CONTRIBUTING: Python tests)."""
    return {'PATH': '/usr/bin:/bin', 'HOME': str(tmp_path/'home'), 'LANG': 'C.UTF-8', 'TMPDIR': str(tmp_path)}


def test_no_saved_activity_input_exists(tmp_path):
    result = subprocess.run([sys.executable, SCRIPTS/'t3-read-receipt.py', str(tmp_path), 'w01', 's.json', 'f.json',
                             '--activity', 'a.json'], capture_output=True, text=True, env=child_env(tmp_path))
    assert result.returncode != 0 and 'unrecognized arguments: --activity' in result.stderr


@pytest.mark.parametrize('kind', ['tool_call', 'command_execution', 'unknown_future_type'])
def test_an_unclassified_item_in_t3_activity_is_refused(tmp_path, kind):
    window = fixture(tmp_path)
    def change(state):
        state['activity']['child']['items'].insert(5, {'runId': 'r', 'type': kind, 'text': 'x'})
        state['activity']['child']['thread']['itemCount'] = 8
        state['threads']['child']['thread']['itemCount'] = 8
    edit_t3(tmp_path, change)
    with pytest.raises(ValueError, match='unknown activity'): record(tmp_path, window)


def test_t3_reasoning_item_is_allowed_only_when_t3_reports_it(tmp_path):
    window = fixture(tmp_path)
    edit_t3(tmp_path, lambda s: s['threads']['child']['thread'].update(itemCount=8))
    with pytest.raises(ValueError, match='not the complete child thread'): record(tmp_path, window)
    def change(state):
        state['activity']['child']['items'].insert(5, {'runId': 'r', 'type': 'reasoning', 'text': 'thinking'})
        state['activity']['child']['thread']['itemCount'] = 8
    edit_t3(tmp_path, change)
    record(tmp_path, window)


@pytest.mark.parametrize('mutation, message', [
    ('truncated', 'truncation'), ('changed_checkpoint', 'changed checkpoint'),
    ('wrong_message_id', 'not the T3 attachment send'), ('other_thread', 'activity thread differs'),
    ('text_differs', 'differ from the thread read')])
def test_t3_activity_must_match_the_thread_read(tmp_path, mutation, message):
    window = fixture(tmp_path)
    def change(state):
        activity = state['activity']['child']
        if mutation == 'truncated': activity['items'][5]['textTruncated'] = True
        if mutation == 'changed_checkpoint': activity['items'][6]['text'] = '["written-file"]'
        if mutation == 'wrong_message_id': activity['items'][4]['messageId'] = 'message:typed-by-agent'
        if mutation == 'other_thread': activity['thread']['threadId'] = 'other'
        if mutation == 'text_differs': activity['items'][5]['text'] = 'forged reply'
    edit_t3(tmp_path, change)
    with pytest.raises(ValueError, match=message): record(tmp_path, window)


# Behaviour 3: the child is bound to this admitted, minted window.

def test_unminted_or_replanned_window_is_unbound(tmp_path):
    window = fixture(tmp_path)
    send, findings = send_notes(tmp_path, window)
    with pytest.raises(ValueError, match='WINDOW_UNBOUND'):
        receipt.record(tmp_path, 'w99', send, findings, t3=FakeT3(tmp_path))
    receipt.policy.begin(tmp_path)
    receipt.policy.admit(tmp_path, [window['images'][0]['image']])
    with pytest.raises(ValueError, match='WINDOW_UNBOUND: window was not minted for this admitted run'):
        receipt.record(tmp_path, 'w01', send, findings, t3=FakeT3(tmp_path))


def test_window_mint_requires_admission_and_a_fresh_name(tmp_path):
    image = tmp_path/'frame.png'; image.write_bytes(PNG)
    receipt.policy.begin(tmp_path)
    with pytest.raises(ValueError, match='COST_ADMISSION_REQUIRED'):
        receipt.policy.mint_window(tmp_path, 'w01', [image])
    receipt.policy.admit(tmp_path, [image])
    receipt.policy.mint_window(tmp_path, 'w01', [image])
    with pytest.raises(ValueError, match='already minted'):
        receipt.policy.mint_window(tmp_path, 'w01', [image])
    with pytest.raises(ValueError, match='1..8 distinct'):
        receipt.policy.mint_window(tmp_path, 'w02', [image]*2)


ENVELOPE = {
    'other_project': (lambda t: t.update(projectId='other'), 'parent project'),
    'other_environment': (lambda t: t.update(link='https://app.t3.codes/threads/99999999-2222-3333-4444-555555555555/child'),
                          'T3 environment'),
    'predates_window': (lambda t: t.update(createdAt='2000-01-01T00:00:00Z'), 'predates its minted window'),
    'wrong_parent': (lambda t: t.update(parentThreadId='other'), 'completed child of this parent'),
    'not_subagent': (lambda t: t.update(relationshipToParent='none'), 'completed child of this parent'),
    'later_run': (lambda t: t.update(latestRunId='other'), 'completed child of this parent'),
    'still_running': (lambda t: t.update(activeRunId='r'), 'completed child of this parent'),
    'wrong_model': (lambda t: t.update(model='wrong'), 'completed child of this parent'),
    'shared_checkout': (lambda t: t.update(worktreePath=None), 'its own worktree'),
    'extra_run': (lambda t: t.update(runCount=3), 'exactly a readiness run'),
}


@pytest.mark.parametrize('mutation', sorted(ENVELOPE))
def test_child_envelope_binds_parent_project_environment_and_window(tmp_path, mutation):
    window = fixture(tmp_path)
    change, message = ENVELOPE[mutation]
    edit_t3(tmp_path, lambda s: change(s['threads']['child']['thread']))
    with pytest.raises(ValueError, match=message): record(tmp_path, window)


def test_isolated_child_must_not_hold_the_parent_workdir(tmp_path):
    window = fixture(tmp_path)
    edit_t3(tmp_path, lambda s: s['threads']['child']['thread'].update(worktreePath=str(tmp_path)))
    with pytest.raises(ValueError, match='shares parent writable checkout'): record(tmp_path, window)


def test_a_sibling_child_for_another_window_cannot_be_reused(tmp_path):
    window = fixture(tmp_path)
    other = tmp_path/'other.png'; other.write_bytes(PNG)
    receipt.policy.admit(tmp_path, [other])
    sibling = receipt.policy.mint_window(tmp_path, 'w02', [other])
    child, _, _ = child_state(sibling)
    # Same stills' bytes, copied answer, but the sibling child carries w02's IDs.
    edit_t3(tmp_path, lambda s: s['threads'].update(child=child))
    with pytest.raises(ValueError, match='minted window ID|opaque image IDs'): record(tmp_path, window)


MESSAGES = {
    'task_lacks_window': (lambda m, w: m[0].update(text='Reply READY FOR ATTACHMENT.'), 'minted window ID'),
    'task_supplies_ids': (lambda m, w: m[0].update(text=m[0]['text'] + ' ' + w['images'][0]['image_id']),
                          'readiness contract only'),
    'task_has_path': (lambda m, w: m[0].update(text=m[0]['text'] + ' ' + w['images'][0]['image']),
                      'not admission identity or paths'),
    'not_ready': (lambda m, w: m[1].update(text='Here is what I expect to see.'), 'readiness contract only'),
    'prompt_lacks_id': (lambda m, w: m[2].update(text='Window ' + w['window_id']), 'exact ordered opaque'),
    'interleaved_pairs': (lambda m, w: m.__setitem__(slice(1, 3), [m[2], m[1]]), 'two ordered request/reply pairs'),
    'reply_in_other_run': (lambda m, w: m[3].update(runId='r0'), 'share one run'),
    'answer_not_json': (lambda m, w: m[3].update(text='{"images": [oops'), 'Expecting value'),
    'missing_reply': (lambda m, w: m.pop(), 'two ordered request/reply pairs'),
}


@pytest.mark.parametrize('mutation', sorted(MESSAGES))
def test_child_messages_must_be_the_readiness_contract_then_one_reply(tmp_path, mutation):
    window = fixture(tmp_path)
    change, message = MESSAGES[mutation]
    edit_t3(tmp_path, lambda s: change(s['threads']['child']['messages'], window))
    with pytest.raises(ValueError, match=message): record(tmp_path, window)


# Behaviour 4: run windows from T3 activity, exact and ordered.

RUNS = {
    'empty': lambda runs: runs.clear(),
    'missing_run': lambda runs: runs.pop(),
    'extra_run': lambda runs: runs.append({**runs[0], 'runId': 'r9'}),
    'wrong_provider': lambda runs: runs[0].update(providerInstanceId='codex'),
    'wrong_executed_model': lambda runs: runs[0].update(executedModel='wrong'),
    'not_completed': lambda runs: runs[0].update(status='failed'),
    'overlapping': lambda runs: runs[1].update(completedAt='2099-01-01T00:00:06Z'),
    'before_window': lambda runs: runs[1].update(requestedAt='2000-01-01T00:00:00Z'),
    'after_thread_update': lambda runs: runs[0].update(completedAt='2100-01-01T00:00:00Z'),
    'reversed_order': lambda runs: (runs[0].update(requestedAt='2099-01-01T00:00:00.5Z',
                                                   completedAt='2099-01-01T00:00:00.9Z')),
}


@pytest.mark.parametrize('mutation', sorted(RUNS))
def test_t3_run_windows_must_cover_the_turns_exactly(tmp_path, mutation):
    window = fixture(tmp_path)
    edit_t3(tmp_path, lambda s: RUNS[mutation](s['activity']['child']['recentRuns']))
    with pytest.raises(ValueError, match='run window'): record(tmp_path, window)


# Behaviour 5: finalize verifies every receipt and counts only verified ones.

def two_windows(tmp_path):
    first = fixture(tmp_path)
    other = tmp_path/'other.png'; other.write_bytes(PNG + b'2')
    receipt.policy.admit(tmp_path, [other])
    second = receipt.policy.mint_window(tmp_path, 'w02', [other])
    child, activity, delivered = child_state(second, child='child2', run='s', ready_run='s0', message=MESSAGE + '2')
    def add(state):
        state['threads']['child2'] = child
        state['activity']['child2'] = activity
        state['delivered'][f'child2 {MESSAGE}2'] = delivered
    edit_t3(tmp_path, add)
    a = record(tmp_path, first)
    b = record(tmp_path, second, child='child2', run='s', message=MESSAGE + '2', folder=tmp_path/'w02')
    return a, b


@pytest.mark.parametrize('invalid_first', [True, False])
def test_finalize_counts_only_verified_windows_in_either_order(tmp_path, invalid_first):
    a, b = two_windows(tmp_path)
    good, bad = (b, a) if invalid_first else (a, b)
    good = good.rename(good.with_name(('z-' if invalid_first else 'a-') + good.name))
    bad = bad.rename(bad.with_name(('a-' if invalid_first else 'z-') + bad.name))
    row = json.loads(bad.read_text())
    row['read_count'] = 99
    bad.write_text(json.dumps(row))
    ledger = check(tmp_path)
    statuses = {Path(w['receipt']).name: (w['status'], w['reads']) for w in ledger['windows']}
    assert ledger['verified_reads'] == 1
    assert statuses[good.name] == ('verified', 1) and statuses[bad.name] == ('unread', 0)
    saved = json.loads((tmp_path/'visual/verified-reads.json').read_text())
    assert saved == ledger


def test_finalize_marks_a_window_unread_when_its_t3_state_changes(tmp_path):
    a, b = two_windows(tmp_path)
    edit_t3(tmp_path, lambda s: s['threads']['child2']['thread'].update(parentThreadId='other'))
    ledger = check(tmp_path)
    assert ledger['verified_reads'] == 1
    assert [w['status'] for w in ledger['windows']].count('unread') == 1


@pytest.mark.parametrize('mutation', ['receipt_hash', 'receipt_count', 'receipt_evidence', 'changed_bytes', 't3_answer'])
def test_mutations_revoke_a_previously_valid_receipt(tmp_path, mutation):
    window = fixture(tmp_path)
    path = record(tmp_path, window)
    check(tmp_path)
    row = json.loads(path.read_text())
    image = window['images'][0]
    if mutation == 'receipt_hash': row['image_sha256'][image['image']] = 'forged'
    if mutation == 'receipt_count': row['read_count'] = 99
    if mutation == 'receipt_evidence': row['evidence_sha256'] = '0'*64
    path.write_text(json.dumps(row))
    if mutation == 'changed_bytes': Path(image['image']).write_bytes(b'changed')
    if mutation == 't3_answer':
        forged = json.dumps({'images': [{'id': image['image_id'], 'finding': 'forged'}]})
        edit_t3(tmp_path, lambda s: (s['threads']['child']['messages'][3].update(text=forged),
                                     s['activity']['child']['items'][5].update(text=forged)))
    with pytest.raises(ValueError, match='no frames were read'): check(tmp_path)


def test_not_determined_finding_earns_no_read(tmp_path):
    window = fixture(tmp_path)
    image_id = window['images'][0]['image_id']
    child, _, _ = child_state(window, findings={image_id: 'NOT DETERMINED: blurred'})
    answer = child['messages'][3]['text']
    edit_t3(tmp_path, lambda s: (s['threads'].update(child=child), s['activity']['child']['items'][5].update(text=answer)))
    path = record(tmp_path, window, findings={image_id: 'NOT DETERMINED: blurred'})
    assert json.loads(path.read_text())['read_count'] == 0
    with pytest.raises(ValueError, match='no frames were read'): check(tmp_path)


def test_findings_must_equal_the_t3_reply(tmp_path):
    window = fixture(tmp_path)
    image_id = window['images'][0]['image_id']
    with pytest.raises(ValueError, match='findings differ'):
        record(tmp_path, window, findings={image_id: 'blue rectangle', 'img_0000000000000000': 'unproven'})


def test_named_reader_override_requires_reason_and_matching_t3_model(tmp_path):
    window = fixture(tmp_path)
    send, findings = send_notes(tmp_path, window)
    with pytest.raises(ValueError, match='requires requesting brief reason'):
        receipt.record(tmp_path, 'w01', send, findings, named_model='named-fixture', t3=FakeT3(tmp_path))
    with pytest.raises(ValueError, match='completed child'):
        receipt.record(tmp_path, 'w01', send, findings, named_model='named-fixture',
                       override_reason='brief names it', t3=FakeT3(tmp_path))


def test_replan_during_t3_read_cannot_earn_the_new_run(tmp_path):
    window = fixture(tmp_path)
    row = json.loads(record(tmp_path, window).read_text())
    class Replanning(FakeT3):
        def delivered(self, thread_id, message_id):
            receipt.policy.begin(tmp_path)
            receipt.policy.admit(tmp_path, [window['images'][0]['image']])
            return super().delivered(thread_id, message_id)
    with pytest.raises(ValueError, match='run changed'):
        receipt.verify(tmp_path, row, t3=Replanning(tmp_path))


# The old command line fails loudly; the skill text names no session folder.

def test_old_provider_session_command_is_refused_loudly(tmp_path):
    for argv in (['w', 'a.json', 's.json', 'f.json', '--provider-session', 'x.jsonl'],
                 ['w', 's.json', 'f.json', '--provider-session=x.jsonl']):
        result = subprocess.run([sys.executable, SCRIPTS/'t3-read-receipt.py', *argv],
                                capture_output=True, text=True, cwd=tmp_path, env=child_env(tmp_path))
        assert result.returncode == 2 and 'REMOVED: --provider-session' in result.stderr
    result = subprocess.run([sys.executable, SCRIPTS/'reader-policy.py', 'w', 'judge.jsonl',
                             '--provider-session', 'x.jsonl'], capture_output=True, text=True, cwd=tmp_path,
                            env=child_env(tmp_path))
    assert result.returncode == 3 and 'REMOVED: --provider-session' in result.stderr


def test_skill_text_names_no_session_folder_or_provider_session():
    root = SCRIPTS.parent
    texts = [p for p in root.rglob('*') if p.suffix in ('.md', '.py', '.sh', '.json')
             and 'tests' not in p.relative_to(root).parts and 'results' not in p.relative_to(root).parts]
    # The two scripts name the old flag only to refuse it (tested above).
    refusers = ('t3-read-receipt.py', 'reader-policy.py')
    for path in texts:
        text = path.read_text(errors='replace')
        assert path.name in refusers or '--provider-session' not in text, path
        assert '.claude/projects' not in text and '.codex/sessions' not in text, path
