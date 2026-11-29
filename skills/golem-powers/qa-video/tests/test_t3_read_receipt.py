"""Run admission cannot be earned by readiness, wrong/stale runs, or tool reads."""
import importlib.util
import json
from pathlib import Path

import pytest

SCRIPTS = Path(__file__).resolve().parents[1]/'scripts'
spec = importlib.util.spec_from_file_location('receipt', SCRIPTS/'t3-read-receipt.py')
receipt = importlib.util.module_from_spec(spec)
spec.loader.exec_module(receipt)


def fixture(tmp_path):
    image = tmp_path/'frame.png'
    image.write_bytes(b'fixture')
    receipt.policy.begin(tmp_path)
    receipt.policy.admit(tmp_path, [image])
    activity = {'thread': {'threadId': 'child', 'relationshipToParent': 'subagent', 'link': 'child-link'},
        'recentRuns': [{'runId': 'r', 'requestedAt': '2099-01-01T00:00:00Z', 'status': 'completed',
            'model': 'claude-sonnet-5-5', 'executedModel': 'claude-sonnet-5-5', 'providerInstanceId': 'claudeAgent'}],
        'items': [{'runId': 'r', 'messageId': 'm', 'type': 'user_message'},
                  {'runId': 'r', 'type': 'assistant_message', 'text': 'blue rectangle; read 1/1'}], 'hasMore': False}
    send = {'threadId': 'child', 'runId': 'r', 'messageId': 'm'}
    return image, activity, send


def record(tmp_path, image, activity, send, finding='blue rectangle'):
    paths = []
    for name, value in [('activity', activity), ('send', send), ('findings', {str(image): finding})]:
        path = tmp_path/(name+'.json')
        path.write_text(json.dumps(value))
        paths.append(path)
    return receipt.record(tmp_path, *paths)


def test_completed_native_attachment_counts_and_changed_bytes_fail(tmp_path):
    image, activity, send = fixture(tmp_path)
    record(tmp_path, image, activity, send)
    receipt.policy.check(tmp_path, '/absent')
    image.write_bytes(b'changed')
    with pytest.raises(ValueError, match='no frames were read'):
        receipt.policy.check(tmp_path, '/absent')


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
    with pytest.raises(ValueError, match='no frames were read'): receipt.policy.check(tmp_path, '/absent')


def test_uncertain_and_prior_run_receipts_do_not_count(tmp_path):
    image, activity, send = fixture(tmp_path)
    record(tmp_path, image, activity, send, 'NOT DETERMINED')
    with pytest.raises(ValueError): receipt.policy.check(tmp_path, '/absent')
    record(tmp_path, image, activity, send)
    receipt.policy.begin(tmp_path)
    receipt.policy.admit(tmp_path, [image])
    with pytest.raises(ValueError): receipt.policy.check(tmp_path, '/absent')


def test_named_reader_override_must_match_and_have_brief_reason(tmp_path):
    image, activity, send = fixture(tmp_path)
    activity['recentRuns'][0].update(model='named-fixture', executedModel='named-fixture')
    with pytest.raises(ValueError): record(tmp_path, image, activity, send)
    # Exports exist from the refused default. An explicit request permits this exact model.
    args = [tmp_path, tmp_path/'activity.json', tmp_path/'send.json', tmp_path/'findings.json']
    with pytest.raises(ValueError): receipt.record(*args, named_model='named-fixture')
    path = receipt.record(*args, named_model='named-fixture', override_reason='brief names this reader')
    assert json.loads(path.read_text())['model'] == 'named-fixture'
    receipt.policy.check(tmp_path, '/absent')
