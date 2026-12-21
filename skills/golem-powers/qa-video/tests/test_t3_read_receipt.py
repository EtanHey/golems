"""T3-state receipts: hostile local receipts never establish image reads.

Fixtures copy the shape of real `t3 thread show --json` output and real
t3_thread_read activity pages (qa-8m89, 2026-12-21). No provider session file
exists anywhere in these tests: receipts must not need one.
"""
from image_fixture import PNG
import copy
import importlib.util
import json
from pathlib import Path
import re
import subprocess
import sys

import pytest

SCRIPTS = Path(__file__).resolve().parents[1]/'scripts'
spec = importlib.util.spec_from_file_location('receipt', SCRIPTS/'t3-read-receipt.py')
receipt = importlib.util.module_from_spec(spec)
spec.loader.exec_module(receipt)
IMAGE_ID = 'opaque_image_0001'
MODEL = 'claude-sonnet-5-5'
MESSAGE = 'message:mcp:attachments:' + 'ab'*32


@pytest.fixture(autouse=True)
def trusted_parent(tmp_path, monkeypatch):
    monkeypatch.setenv('T3CODE_THREAD_ID', 'parent')
    monkeypatch.setattr(Path, 'home', classmethod(lambda cls: tmp_path/'home'))


def live_read(tmp_path):
    return lambda _: json.loads((tmp_path/'live.json').read_text())


def unavailable(_):
    raise subprocess.CalledProcessError(1, ['t3', 'thread', 'show'])


def check(tmp_path, read_thread=None):
    return receipt.policy.check(tmp_path, '/absent', read_thread=read_thread or live_read(tmp_path))


def edit_live(tmp_path, change):
    live = json.loads((tmp_path/'live.json').read_text())
    change(live)
    (tmp_path/'live.json').write_text(json.dumps(live))


def fixture(tmp_path, answer=None, worktree='/isolated-reader'):
    image = tmp_path/'frame.png'
    image.write_bytes(PNG)
    receipt.policy.begin(tmp_path)
    receipt.policy.admit(tmp_path, [image])
    ready = 'You are a visual gatherer. Use no tools. Reply READY FOR ATTACHMENT.'
    prompt = f'Window w01. 1 image attached, in this order:\n1. {IMAGE_ID} pts_s=1.000'
    if answer is None:
        answer = json.dumps({'images': [{'id': IMAGE_ID, 'finding': 'blue rectangle'}]})
    thread = {'threadId': 'child', 'parentThreadId': 'parent', 'relationshipToParent': 'subagent',
              'latestRunId': 'r', 'status': 'completed', 'activeRunId': None, 'model': MODEL,
              'providerInstanceId': 'claudeAgent', 'worktreePath': worktree, 'link': 'child-link',
              'runCount': 2, 'itemCount': 7 if worktree else 6,
              'createdAt': '2099-01-01T00:00:00Z', 'updatedAt': '2099-01-01T00:00:09Z'}
    messages = [{'runId': 'r0', 'role': 'user', 'text': ready},
                {'runId': 'r0', 'role': 'assistant', 'text': 'READY FOR ATTACHMENT'},
                {'runId': 'r', 'role': 'user', 'text': prompt},
                {'runId': 'r', 'role': 'assistant', 'text': answer}]
    (tmp_path/'live.json').write_text(json.dumps({'thread': thread, 'messages': messages, 'error': None}))
    run = {'status': 'completed', 'model': MODEL, 'executedModel': MODEL, 'providerInstanceId': 'claudeAgent'}
    prep = {'runId': 'r0', 'type': 'command_execution',
            'itemId': 'turn-item:provider:claudeAgent:native-item:workspace-preparation%3Ar0',
            'title': 'Workspace ready', 'text': '$ Preparing workspace\nWorkspace preparation completed.',
            'status': 'completed', 'messageId': None, 'createdBy': None, 'creationSource': None,
            'textTruncated': False}
    items = [{'runId': 'r0', 'messageId': 'task', 'type': 'user_message', 'text': ready},
             *([prep] if worktree else []),
             {'runId': 'r0', 'type': 'assistant_message', 'text': 'READY FOR ATTACHMENT'},
             {'runId': 'r0', 'type': 'checkpoint', 'text': '[]'},
             {'runId': 'r', 'messageId': MESSAGE, 'type': 'user_message', 'text': prompt},
             {'runId': 'r', 'type': 'assistant_message', 'text': answer},
             {'runId': 'r', 'type': 'checkpoint', 'text': '[]'}]
    activity = {'thread': copy.deepcopy(thread),
                'recentRuns': [{**run, 'runId': 'r', 'requestedAt': '2099-01-01T00:00:05Z'},
                               {**run, 'runId': 'r0', 'requestedAt': '2099-01-01T00:00:01Z'}],
                'items': items, 'hasMore': False}
    send = {'threadId': 'child', 'runId': 'r', 'messageId': MESSAGE, 'attachments': [{
        'id': 'pending-upload-id-1', 'image_id': IMAGE_ID, 'image': str(image), 'name': 'w01_1.png',
        'mimeType': 'image/png', 'sizeBytes': len(PNG), 'sha256': receipt.hashlib.sha256(PNG).hexdigest()}]}
    return image, activity, send


def record(tmp_path, image, activity, send, finding='blue rectangle', *, saved=False, read_thread=None):
    """Record a receipt. `saved` also passes the saved t3_thread_read pages."""
    for name, value in [('activity', activity), ('send', send), ('findings', {IMAGE_ID: finding})]:
        (tmp_path/(name+'.json')).write_text(json.dumps(value))
    return receipt.record(tmp_path, tmp_path/'send.json', tmp_path/'findings.json',
                          activity_path=tmp_path/'activity.json' if saved else None,
                          read_thread=read_thread or live_read(tmp_path))


def test_gatherer_contract_example_passes_receipt_parser(tmp_path):
    contract = (SCRIPTS.parent/'agents/visual-gatherer.md').read_text()
    example = re.search(r'`(\{"images":.*?\})`', contract)
    assert example and 'JSON only' in contract, 'gatherer must specify a JSON-only reply'
    assert 'no footer' in contract and 'read N/M' not in contract
    answer = (example[1].replace('<opaque image id>', IMAGE_ID)
              .replace('visible facts or NOT DETERMINED', 'blue rectangle'))
    image, activity, send = fixture(tmp_path, answer=answer)
    path = record(tmp_path, image, activity, send)
    assert json.loads(path.read_text())['read_count'] == 1


def test_fresh_t3_read_alone_earns_a_receipt_with_no_session_file(tmp_path):
    image, activity, send = fixture(tmp_path)
    path = record(tmp_path, image, activity, send)
    row = json.loads(path.read_text())
    assert row['read_count'] == 1 and row['image_sha256'] == {str(image): send['attachments'][0]['sha256']}
    assert 'provider_session_id' not in row and row['child_thread_id'] == 'child'
    # The script saves its own T3 read; no agent retypes that JSON.
    assert json.loads((tmp_path/'t3-state.json').read_text()) == json.loads((tmp_path/'live.json').read_text())
    assert row['source_thread'] == json.loads((tmp_path/'live.json').read_text())
    assert not (tmp_path/'home').exists()
    check(tmp_path)


def test_shared_checkout_child_without_extra_items_is_receipted(tmp_path):
    """Gatherers in one shared checkout: no one-session-per-folder rule remains."""
    image, activity, send = fixture(tmp_path, worktree=None)
    record(tmp_path, image, activity, send)
    check(tmp_path)


def test_completed_attachment_is_reread_at_check_and_changed_bytes_fail(tmp_path):
    image, activity, send = fixture(tmp_path)
    record(tmp_path, image, activity, send)
    check(tmp_path)
    image.write_bytes(b'changed')
    with pytest.raises(ValueError, match='no frames were read'): check(tmp_path)


LIVE_MUTATIONS = {
    'ready_reply': (lambda l: l['messages'][3].update(text='READY FOR ATTACHMENT'), None),
    'wrong_model': (lambda l: l['thread'].update(model='wrong'), 'completed child of this parent'),
    'wrong_parent': (lambda l: l['thread'].update(parentThreadId='other'), 'completed child of this parent'),
    'not_subagent': (lambda l: l['thread'].update(relationshipToParent='none'), 'completed child of this parent'),
    'later_run': (lambda l: l['thread'].update(latestRunId='other'), 'completed child of this parent'),
    'still_running': (lambda l: l['thread'].update(activeRunId='r'), 'completed child of this parent'),
    'tool_item': (lambda l: l['thread'].update(itemCount=8), 'unclassified T3 items'),
    'predates_run': (lambda l: l['thread'].update(createdAt='2000-01-01T00:00:00Z'), 'predates this run'),
    'missing_reply': (lambda l: l['messages'].pop(), 'one user message then one reply'),
    'two_replies': (lambda l: l['messages'].append(dict(l['messages'][3])), 'one user message then one reply'),
    'reply_before_attachments': (lambda l: l['messages'].__setitem__(slice(2, 4), l['messages'][2:4][::-1]),
                                 'one user message then one reply'),
    'attachments_not_last': (lambda l: l['messages'].extend([{**l['messages'][0], 'runId': 'r9'},
                                                             {**l['messages'][1], 'runId': 'r9'}]),
                             'last of all child runs'),
    'prompt_lacks_id': (lambda l: l['messages'][2].update(text='images attached'), 'exact ordered opaque'),
    'prompt_has_path': (lambda l: l['messages'][2].update(text=l['messages'][2]['text'] + ' /frame.png'), None),
}


@pytest.mark.parametrize('mutation', sorted(LIVE_MUTATIONS))
def test_t3_state_mutations_refuse_record_and_check(tmp_path, mutation):
    image, activity, send = fixture(tmp_path)
    change, message = LIVE_MUTATIONS[mutation]
    if mutation == 'prompt_has_path':
        change = lambda l: l['messages'][2].update(text=l['messages'][2]['text'] + ' ' + str(image))
        message = 'opaque IDs, not admission identity or paths'
    edit_live(tmp_path, change)
    with pytest.raises(ValueError, match=message): record(tmp_path, image, activity, send)
    with pytest.raises(ValueError, match='no frames were read'): check(tmp_path)


@pytest.mark.parametrize('mutation', ['not_attachment_message', 'sha', 'size', 'mime'])
def test_send_must_match_t3_attachment_and_admitted_bytes(tmp_path, mutation):
    image, activity, send = fixture(tmp_path)
    attached = send['attachments'][0]
    if mutation == 'not_attachment_message': send['messageId'] = 'message:typed-by-agent'
    if mutation == 'sha': attached['sha256'] = '0'*64
    if mutation == 'size': attached['sizeBytes'] += 1
    if mutation == 'mime': attached['mimeType'] = 'image/jpeg'
    message = 'not a T3 attachment message' if mutation == 'not_attachment_message' else 'differ from admitted image'
    with pytest.raises(ValueError, match=message): record(tmp_path, image, activity, send)


def test_uncertain_and_prior_run_receipts_do_not_count(tmp_path):
    image, activity, send = fixture(tmp_path)
    with pytest.raises(ValueError): record(tmp_path, image, activity, send, 'NOT DETERMINED')
    record(tmp_path, image, activity, send)
    receipt.policy.begin(tmp_path); receipt.policy.admit(tmp_path, [image])
    with pytest.raises(ValueError): check(tmp_path)


@pytest.mark.parametrize('mutation', ['receipt_hash', 'receipt_count', 'receipt_evidence', 't3_answer',
                                      't3_later_run', 't3_wrong_parent', 't3_tool_item', 't3_unavailable'])
def test_t3_mutations_revoke_previously_valid_receipt(tmp_path, mutation):
    image, activity, send = fixture(tmp_path)
    path = record(tmp_path, image, activity, send)
    check(tmp_path)
    row = json.loads(path.read_text())
    if mutation == 'receipt_hash': row['image_sha256'][str(image)] = 'forged'
    if mutation == 'receipt_count': row['read_count'] = 99
    if mutation == 'receipt_evidence': row['evidence_sha256'] = '0'*64
    path.write_text(json.dumps(row))
    if mutation == 't3_answer':
        edit_live(tmp_path, lambda l: l['messages'][3].update(
            text=json.dumps({'images': [{'id': IMAGE_ID, 'finding': 'forged'}]})))
    if mutation == 't3_later_run': edit_live(tmp_path, lambda l: l['thread'].update(latestRunId='other'))
    if mutation == 't3_wrong_parent': edit_live(tmp_path, lambda l: l['thread'].update(parentThreadId='other'))
    if mutation == 't3_tool_item': edit_live(tmp_path, lambda l: l['thread'].update(itemCount=8))
    read = unavailable if mutation == 't3_unavailable' else None
    with pytest.raises(ValueError, match='no frames were read'): check(tmp_path, read)


def test_isolated_child_must_not_hold_the_parent_workdir(tmp_path):
    image, activity, send = fixture(tmp_path, worktree=str(tmp_path))
    with pytest.raises(ValueError, match='shares parent writable checkout'):
        record(tmp_path, image, activity, send)


def test_nine_attachments_in_one_send_refused(tmp_path):
    image, activity, send = fixture(tmp_path)
    send['attachments'] *= 9
    with pytest.raises(ValueError, match='1..8 attachments'): record(tmp_path, image, activity, send)


def test_image_id_substring_is_not_an_exact_prompt_identifier(tmp_path):
    image, activity, send = fixture(tmp_path)
    send['attachments'][0]['image_id'] = IMAGE_ID[:-1]
    with pytest.raises(ValueError, match='exact ordered opaque'):
        record(tmp_path, image, activity, send)


def test_named_reader_override_requires_reason_and_matching_t3_model(tmp_path):
    image, activity, send = fixture(tmp_path)
    record(tmp_path, image, activity, send)
    args = [tmp_path, tmp_path/'send.json', tmp_path/'findings.json']
    with pytest.raises(ValueError, match='requires requesting brief reason'):
        receipt.record(*args, named_model='named-fixture', read_thread=live_read(tmp_path))
    with pytest.raises(ValueError, match='completed child'):
        receipt.record(*args, named_model='named-fixture', override_reason='brief names it',
                       read_thread=live_read(tmp_path))


def test_two_findings_with_one_attachment_refused(tmp_path):
    image, activity, send = fixture(tmp_path)
    record(tmp_path, image, activity, send)
    p = tmp_path/'findings.json'
    p.write_text(json.dumps({IMAGE_ID: 'blue rectangle', 'opaque_image_0002': 'unproven'}))
    with pytest.raises(ValueError, match='findings differ'):
        receipt.record(tmp_path, tmp_path/'send.json', p, read_thread=live_read(tmp_path))


def test_replan_during_t3_read_cannot_earn_the_new_run(tmp_path):
    image, activity, send = fixture(tmp_path)
    path = record(tmp_path, image, activity, send)
    row = json.loads(path.read_text())
    def replanned(thread_id):
        result = live_read(tmp_path)(thread_id)
        receipt.policy.begin(tmp_path)
        receipt.policy.admit(tmp_path, [image])
        return result
    with pytest.raises(ValueError, match='run changed'):
        receipt.verify(tmp_path, row, read_thread=replanned)


# Saved t3_thread_read pages: the fallback when the t3 CLI cannot answer.

def test_saved_activity_earns_receipt_when_t3_cli_is_unavailable(tmp_path):
    image, activity, send = fixture(tmp_path)
    path = record(tmp_path, image, activity, send, saved=True, read_thread=unavailable)
    assert json.loads(path.read_text())['read_count'] == 1
    assert not (tmp_path/'t3-state.json').exists()
    check(tmp_path, unavailable)


def test_no_t3_source_at_all_is_refused(tmp_path):
    image, activity, send = fixture(tmp_path)
    with pytest.raises(ValueError, match='T3_STATE_UNAVAILABLE'):
        record(tmp_path, image, activity, send, read_thread=unavailable)


@pytest.mark.parametrize('mutation', ['tool_item', 'changed_checkpoint', 'truncated', 'wrong_message',
                                      'executed_model', 'run_predates', 'missing_item'])
def test_saved_activity_is_verified_not_trusted(tmp_path, mutation):
    image, activity, send = fixture(tmp_path)
    items = activity['items']
    if mutation == 'tool_item':
        items.append({'runId': 'r', 'type': 'tool_call'}); activity['thread']['itemCount'] += 1
    if mutation == 'changed_checkpoint': items[-1]['text'] = '["written-file"]'
    if mutation == 'truncated': items[-2]['textTruncated'] = True
    if mutation == 'wrong_message': items[4]['messageId'] = 'other'
    if mutation == 'executed_model': activity['recentRuns'][0]['executedModel'] = 'wrong'
    if mutation == 'run_predates': activity['recentRuns'][1]['requestedAt'] = '2000-01-01T00:00:00Z'
    if mutation == 'missing_item': items.pop()
    with pytest.raises(ValueError): record(tmp_path, image, activity, send, saved=True, read_thread=unavailable)


def test_saved_activity_must_agree_with_fresh_t3(tmp_path):
    image, activity, send = fixture(tmp_path)
    record(tmp_path, image, activity, send, saved=True)
    check(tmp_path)
    activity['items'][-2]['text'] = json.dumps({'images': [{'id': IMAGE_ID, 'finding': 'other'}]})
    with pytest.raises(ValueError, match='differs from fresh T3'):
        record(tmp_path, image, activity, send, saved=True)
    image, activity, send = fixture(tmp_path)
    activity['items'].pop(3)  # a checkpoint: same messages, one item short
    activity['thread']['itemCount'] -= 1
    with pytest.raises(ValueError, match='not the complete child thread'):
        record(tmp_path, image, activity, send, saved=True)


def test_saved_activity_explains_a_reasoning_item_the_count_rule_cannot(tmp_path):
    image, activity, send = fixture(tmp_path)
    edit_live(tmp_path, lambda l: l['thread'].update(itemCount=8))
    with pytest.raises(ValueError, match='unclassified T3 items'): record(tmp_path, image, activity, send)
    activity['items'].insert(5, {'runId': 'r', 'type': 'reasoning', 'text': 'thinking'})
    activity['thread']['itemCount'] = 8
    record(tmp_path, image, activity, send, saved=True)


# The old command line must fail loudly, never quietly pass or half-run.

def test_old_provider_session_command_is_refused_loudly(tmp_path):
    for argv in (['w', 'a.json', 's.json', 'f.json', '--provider-session', 'x.jsonl'],
                 ['w', 's.json', 'f.json', '--provider-session=x.jsonl']):
        result = subprocess.run([sys.executable, SCRIPTS/'t3-read-receipt.py', *argv],
                                capture_output=True, text=True, cwd=tmp_path)
        assert result.returncode == 2 and 'REMOVED: --provider-session' in result.stderr
    result = subprocess.run([sys.executable, SCRIPTS/'reader-policy.py', 'w', 'judge.jsonl',
                             '--provider-session', 'x.jsonl'], capture_output=True, text=True, cwd=tmp_path)
    assert result.returncode == 3 and 'REMOVED: --provider-session' in result.stderr
    assert 'NO_READS' not in result.stderr and 'no frames were read' not in result.stderr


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
