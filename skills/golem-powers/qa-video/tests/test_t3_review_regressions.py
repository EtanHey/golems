"""Adverse cases from the independent reviews; no live inference."""
import json

import pytest

from test_t3_read_receipt import fixture, record, receipt, edit_t3, trusted_parent, FakeT3


def test_handwritten_minimal_receipt_cannot_finalize(tmp_path):
    fixture(tmp_path)
    admission = json.loads((tmp_path/'visual/cost-admission.json').read_text())
    receipt.policy.save(tmp_path/'helper-receipts/forged.json', {
        'provider': 't3-attachment', 'run_id': admission['run_id'], 'exit_code': 0,
        'read_count': 1, 'image_sha256': admission['image_sha256']})
    with pytest.raises(ValueError, match='no frames were read'):
        receipt.policy.check(tmp_path, '/absent', t3=FakeT3(tmp_path))
    ledger = json.loads((tmp_path/'visual/verified-reads.json').read_text())
    assert ledger['verified_reads'] == 0 and ledger['windows'][0]['status'] == 'unread'


def test_checkpoint_with_changes_fails_closed(tmp_path):
    window = fixture(tmp_path)
    edit_t3(tmp_path, lambda s: s['activity']['child']['items'][3].update(text='["written-file"]'))
    with pytest.raises(ValueError, match='changed checkpoint'): record(tmp_path, window)


def test_no_delivered_attachment_cannot_earn_read(tmp_path):
    window = fixture(tmp_path)
    edit_t3(tmp_path, lambda s: s['delivered'].clear())
    with pytest.raises(ValueError, match='DELIVERY_UNVERIFIED'): record(tmp_path, window)
