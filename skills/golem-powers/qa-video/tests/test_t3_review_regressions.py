"""Adverse cases from the first independent review; no live inference."""
import json

import pytest

from test_t3_read_receipt import fixture, record, receipt, trusted_parent, unavailable


def test_handwritten_minimal_receipt_cannot_finalize(tmp_path):
    image, activity, send = fixture(tmp_path)
    admission = json.loads((tmp_path/'visual/cost-admission.json').read_text())
    receipt.policy.save(tmp_path/'helper-receipts/forged.json', {
        'provider': 't3-attachment', 'run_id': admission['run_id'], 'exit_code': 0,
        'read_count': 1, 'image_sha256': admission['image_sha256']})
    with pytest.raises(ValueError):
        receipt.policy.check(tmp_path, '/absent')


@pytest.mark.parametrize('kind', ['command_execution', 'tool_call'])
def test_execution_activity_type_fails_closed(tmp_path, kind):
    image, activity, send = fixture(tmp_path)
    activity['items'].append({'runId': 'r', 'type': kind})
    with pytest.raises(ValueError): record(tmp_path, image, activity, send, saved=True, read_thread=unavailable)


def test_checkpoint_with_changes_fails_closed(tmp_path):
    image, activity, send = fixture(tmp_path)
    activity['items'].append({'runId': 'r', 'type': 'checkpoint', 'text': '["written-file"]'})
    with pytest.raises(ValueError): record(tmp_path, image, activity, send, saved=True, read_thread=unavailable)


def test_no_proven_attachment_cannot_earn_read(tmp_path):
    image, activity, send = fixture(tmp_path)
    send["attachments"] = []
    with pytest.raises(ValueError): record(tmp_path, image, activity, send)
