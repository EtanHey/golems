"""Fresh-source evidence gates: hostile local receipts never establish image reads."""
from image_fixture import PNG
import base64
import copy
import importlib.util
import json
from pathlib import Path
import re

import pytest

SCRIPTS = Path(__file__).resolve().parents[1]/'scripts'
spec = importlib.util.spec_from_file_location('receipt', SCRIPTS/'t3-read-receipt.py')
receipt = importlib.util.module_from_spec(spec)
spec.loader.exec_module(receipt)
SID = '11111111-2222-3333-4444-555555555555'
IMAGE_ID = 'opaque_image_0001'
# The checker expects the claude.subagent.cheap model, so the fixture follows the role file.
READER = receipt.expected_model({'reader_provider': 'claudeAgent'})


@pytest.fixture(autouse=True)
def trusted_parent(tmp_path, monkeypatch):
    monkeypatch.setenv('T3CODE_THREAD_ID', 'parent')
    monkeypatch.setattr(Path, 'home', classmethod(lambda cls: tmp_path/'home'))


def session_path(tmp_path):
    return tmp_path/'home/.claude/projects/-isolated-reader'/f'{SID}.jsonl'


def live_read(tmp_path):
    return lambda _: json.loads((tmp_path/'live.json').read_text())


def live_hub(tmp_path):
    return lambda session_id, windows: json.loads((tmp_path/'hub.json').read_text())


def check(tmp_path):
    return receipt.policy.check(tmp_path, '/absent', [session_path(tmp_path)], read_thread=live_read(tmp_path), read_hub=live_hub(tmp_path))


def fixture(tmp_path, answer=None):
    image = tmp_path/'frame.png'
    image.write_bytes(PNG)
    receipt.policy.begin(tmp_path)
    receipt.policy.admit(tmp_path, [image])
    prompt = f'Read attached image {IMAGE_ID}. Return images JSON with id/finding. No tools.'
    if answer is None:
        answer = json.dumps({'images': [{'id': IMAGE_ID, 'finding': 'blue rectangle'}]})
    activity = {'thread': {'threadId': 'child', 'relationshipToParent': 'subagent', 'link': 'child-link'},
        'recentRuns': [{'runId': 'r', 'requestedAt': '2099-01-01T00:00:00Z', 'completedAt': '2099-01-01T00:00:03Z',
            'status': 'completed', 'model': READER, 'executedModel': READER, 'providerInstanceId': 'claudeAgent'}],
        'items': [{'runId': 'r', 'messageId': 'm', 'type': 'user_message', 'text': prompt},
                  {'runId': 'r', 'type': 'assistant_message', 'text': answer}], 'hasMore': False}
    send = {'threadId': 'child', 'runId': 'r', 'messageId': 'm', 'attachments': [{
        'id': 't3-upload-id', 'image_id': IMAGE_ID, 'image': str(image), 'name': IMAGE_ID+'.png',
        'mimeType': 'image/png', 'sizeBytes': len(PNG), 'sha256': receipt.hashlib.sha256(PNG).hexdigest()}]}
    live = {'thread': {'threadId': 'child', 'parentThreadId': 'parent', 'relationshipToParent': 'subagent',
        'latestRunId': 'r', 'status': 'completed', 'activeRunId': None, 'model': READER,
        'providerInstanceId': 'claudeAgent', 'worktreePath': '/isolated-reader', 'link': 'child-link',
        'updatedAt': '2099-01-01T00:00:04Z', 'runCount': 1},
        'messages': [{'runId': 'r', 'role': 'user', 'text': prompt}, {'runId': 'r', 'role': 'assistant', 'text': answer}]}
    (tmp_path/'live.json').write_text(json.dumps(live))
    (tmp_path/'hub.json').write_text(json.dumps([{'ts': '2099-01-01 00:00:01.500',
        'session_id': SID, 'model': READER, 'auth_type': 'oauth',
        'status_code': 200, 'request_id': 'hub-request-1'}]))
    source = session_path(tmp_path)
    source.parent.mkdir(parents=True)
    source.write_text('\n'.join(map(json.dumps, [
        {'type': 'user', 'timestamp': '2099-01-01T00:00:01Z', 'sessionId': SID, 'message': {'content': [
            {'type': 'image', 'source': {'type': 'base64', 'media_type': 'image/png', 'data': base64.b64encode(PNG).decode()}},
            {'type': 'text', 'text': prompt}]}},
        {'type': 'assistant', 'timestamp': '2099-01-01T00:00:02Z', 'sessionId': SID,
            'message': {'model': READER, 'content': [{'type': 'text', 'text': answer}]}}
    ])))
    return image, activity, send


def record(tmp_path, image, activity, send, finding='blue rectangle'):
    paths = []
    for name, value in [('activity', activity), ('send', send), ('findings', {IMAGE_ID: finding})]:
        path = tmp_path/(name+'.json'); path.write_text(json.dumps(value)); paths.append(path)
    return receipt.record(tmp_path, *paths, provider_session=session_path(tmp_path), read_thread=live_read(tmp_path), read_hub=live_hub(tmp_path))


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


@pytest.mark.parametrize('event', [
    {'type': 'api-request-route', 'provider': 'example', 'credential': 'example'},
    {'type': 'agent-name', 'agentName': 'Example reader'},
    {'type': 'pr-link', 'prNumber': 1, 'prRepository': 'example/project',
     'prUrl': 'https://example.invalid/example/project/pull/1', 'timestamp': '2099-01-01T00:00:02Z'},
    {'type': 'tools-used', 'tools': ['ExampleTool']},
    {'type': 'unknown-route'},
], ids=['request-route', 'agent-name', 'pr-link', 'tools-used', 'unknown'])
def test_claude_session_record_allowlist(tmp_path, event):
    image, activity, send = fixture(tmp_path)
    with session_path(tmp_path).open('a') as session:
        session.write('\n'+json.dumps({**event, 'sessionId': SID}))
    if event['type'] == 'unknown-route':
        with pytest.raises(ValueError, match='unknown provider session type'):
            record(tmp_path, image, activity, send)
    else:
        assert json.loads(record(tmp_path, image, activity, send).read_text())['read_count'] == 1


def test_completed_attachment_is_reread_at_check_and_changed_bytes_fail(tmp_path):
    image, activity, send = fixture(tmp_path)
    record(tmp_path, image, activity, send)
    check(tmp_path)
    image.write_bytes(b'changed')
    with pytest.raises(ValueError, match='no frames were read'): check(tmp_path)


@pytest.mark.parametrize('mutation', ['ready', 'stale', 'wrong_model', 'tools', 'truncated', 'wrong_message', 'incomplete'])
def test_invalid_sources_do_not_count(tmp_path, mutation):
    image, activity, send = fixture(tmp_path)
    if mutation == 'ready': activity['items'][1]['text'] = 'READY FOR ATTACHMENT'
    if mutation == 'stale': activity['recentRuns'][0]['requestedAt'] = '2000-01-01T00:00:00Z'
    if mutation == 'wrong_model': activity['recentRuns'][0]['executedModel'] = 'wrong'
    if mutation == 'tools': activity['items'].append({'runId': 'r', 'type': 'tool_call'})
    if mutation == 'truncated': activity['items'][1]['textTruncated'] = True
    if mutation == 'wrong_message': send['messageId'] = 'other'
    if mutation == 'incomplete': activity['hasMore'] = True
    with pytest.raises(ValueError): record(tmp_path, image, activity, send)
    with pytest.raises(ValueError): check(tmp_path)


def test_uncertain_and_prior_run_receipts_do_not_count(tmp_path):
    image, activity, send = fixture(tmp_path)
    with pytest.raises(ValueError): record(tmp_path, image, activity, send, 'NOT DETERMINED')
    record(tmp_path, image, activity, send)
    receipt.policy.begin(tmp_path); receipt.policy.admit(tmp_path, [image])
    with pytest.raises(ValueError): check(tmp_path)


@pytest.mark.parametrize('mutation', ['receipt_hash', 'receipt_count', 'live_tools', 'live_unknown', 'live_answer', 'log_missing', 't3_later_run', 't3_wrong_parent'])
def test_fresh_source_mutations_revoke_previously_valid_receipt(tmp_path, mutation):
    image, activity, send = fixture(tmp_path)
    path = record(tmp_path, image, activity, send)
    check(tmp_path)
    row = json.loads(path.read_text())
    if mutation == 'receipt_hash': row['image_sha256'][str(image)] = 'forged'
    if mutation == 'receipt_count': row['read_count'] = 99
    path.write_text(json.dumps(row))
    if mutation.startswith('live_'):
        events = [json.loads(l) for l in session_path(tmp_path).read_text().splitlines()]
        if mutation == 'live_tools': events[1]['message']['content'].append({'type': 'tool_use', 'name': 'Write'})
        if mutation == 'live_unknown': events.append({'type': 'future_execution', 'sessionId': SID})
        if mutation == 'live_answer': events[1]['message']['content'][0]['text'] = 'forged response'
        session_path(tmp_path).write_text('\n'.join(map(json.dumps, events)))
    if mutation == 'log_missing': session_path(tmp_path).rename(session_path(tmp_path).with_suffix('.unavailable'))
    if mutation.startswith('t3_'):
        live = json.loads((tmp_path/'live.json').read_text())
        live['thread']['latestRunId' if mutation == 't3_later_run' else 'parentThreadId'] = 'other'
        (tmp_path/'live.json').write_text(json.dumps(live))
    with pytest.raises(ValueError, match='no frames were read'): check(tmp_path)


def test_two_claimed_images_with_one_source_image_is_refused(tmp_path):
    image, activity, send = fixture(tmp_path)
    other = tmp_path/'other.png'; other.write_bytes(image.read_bytes())
    receipt.policy.admit(tmp_path, [other])
    second = {**send['attachments'][0], 'id': 'different-upload', 'image_id': 'opaque_image_0002', 'image': str(other)}
    send['attachments'].append(second)
    # Include both IDs in live prompt so the test reaches actual image-count validation.
    for item in [activity['items'][0]]: item['text'] += ' opaque_image_0002'
    live = json.loads((tmp_path/'live.json').read_text()); live['messages'][0]['text'] = activity['items'][0]['text']
    (tmp_path/'live.json').write_text(json.dumps(live))
    events = [json.loads(l) for l in session_path(tmp_path).read_text().splitlines()]
    events[0]['message']['content'][1]['text'] = live['messages'][0]['text']
    session_path(tmp_path).write_text('\n'.join(map(json.dumps, events)))
    with pytest.raises(ValueError, match='claimed image count'): record(tmp_path, image, activity, send)


def test_nine_attachments_in_one_send_refused(tmp_path):
    image, activity, send = fixture(tmp_path)
    send['attachments'] *= 9
    with pytest.raises(ValueError, match='1..8 attachments'): record(tmp_path, image, activity, send)


def test_named_reader_override_requires_exact_live_sources_and_reason(tmp_path):
    image, activity, send = fixture(tmp_path)
    record(tmp_path, image, activity, send)
    args = [tmp_path, tmp_path/'activity.json', tmp_path/'send.json', tmp_path/'findings.json']
    with pytest.raises(ValueError): receipt.record(*args, provider_session=session_path(tmp_path), named_model='named-fixture', read_thread=live_read(tmp_path), read_hub=live_hub(tmp_path))
    with pytest.raises(ValueError): receipt.record(*args, provider_session=session_path(tmp_path), named_model='named-fixture', override_reason='brief names it', read_thread=live_read(tmp_path), read_hub=live_hub(tmp_path))


def test_two_findings_with_one_attachment_refused(tmp_path):
    image, activity, send = fixture(tmp_path)
    record(tmp_path, image, activity, send)
    p = tmp_path/'findings.json'
    p.write_text(json.dumps({IMAGE_ID: 'blue rectangle', 'opaque_image_0002': 'unproven'}))
    with pytest.raises(ValueError, match='findings differ'):
        receipt.record(tmp_path, tmp_path/'activity.json', tmp_path/'send.json', p,
                       provider_session=session_path(tmp_path), read_thread=live_read(tmp_path), read_hub=live_hub(tmp_path))


def test_saved_provider_copy_under_checkout_is_not_live_source(tmp_path):
    image, activity, send = fixture(tmp_path)
    record(tmp_path, image, activity, send)
    copied = tmp_path/f'{SID}.jsonl'; copied.write_bytes(session_path(tmp_path).read_bytes())
    with pytest.raises(ValueError, match='canonical live provider'):
        receipt.record(tmp_path, tmp_path/'activity.json', tmp_path/'send.json', tmp_path/'findings.json',
                       provider_session=copied, read_thread=live_read(tmp_path), read_hub=live_hub(tmp_path))


def test_only_exact_service_workspace_preparation_before_provider_is_allowed(tmp_path):
    from urllib.parse import quote
    image, activity, send = fixture(tmp_path)
    prep = {'runId': 'setup', 'type': 'command_execution',
            'itemId': 'turn-item:provider:claudeAgent:native-item:workspace-preparation%3A'+quote('setup', safe=''),
            'title': 'Workspace ready', 'text': '$ Preparing workspace\nWorkspace preparation completed.',
            'status': 'completed', 'messageId': None, 'createdBy': None, 'creationSource': None,
            'updatedAt': '2099-01-01T00:00:00Z'}
    activity['items'].insert(0, prep)
    record(tmp_path, image, activity, send)
    check(tmp_path)
    prep['updatedAt'] = '2099-01-01T00:00:02Z'
    with pytest.raises(ValueError, match='precede every provider'): record(tmp_path, image, activity, send)
    prep['updatedAt'] = '2099-01-01T00:00:00Z'; prep['text'] = '$ arbitrary agent command'
    with pytest.raises(ValueError, match='unknown activity'): record(tmp_path, image, activity, send)
