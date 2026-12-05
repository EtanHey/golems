"""Final-review planted-session probe and immutable upstream evidence binding."""
from contextlib import nullcontext
import json
import ssl
import sys
from unittest.mock import Mock

import pytest

from test_t3_read_receipt import (
    fixture, record, receipt, session_path, live_read, trusted_parent, SID, IMAGE_ID, live_hub, check,
)

WINDOWS = [{'requestedAt': '2099-01-01T00:00:00Z', 'completedAt': '2099-01-01T00:00:03Z'}]


@pytest.fixture
def hub_urlopen(monkeypatch):
    monkeypatch.setenv('CLICKHOUSE_URL', 'https://example.invalid')
    response = Mock()
    response.status = 200
    response.headers = {}
    response.read.return_value = b''
    urlopen = Mock(return_value=nullcontext(response))
    monkeypatch.setattr(receipt, 'urlopen', urlopen)
    return urlopen


def test_fresh_hub_uses_verified_system_ca_context(monkeypatch, hub_urlopen):
    create_context = Mock(wraps=ssl.create_default_context)
    monkeypatch.setattr(ssl, 'create_default_context', create_context)

    assert receipt.fresh_hub(SID, WINDOWS) == []
    system_bundle = '/etc/ssl/cert.pem' if sys.platform == 'darwin' else ssl.get_default_verify_paths().openssl_cafile
    create_context.assert_called_once_with(cafile=system_bundle)
    context = hub_urlopen.call_args.kwargs['context']
    assert context.verify_mode == ssl.CERT_REQUIRED
    assert context.check_hostname
    assert context.get_ca_certs()


def test_fresh_hub_refuses_missing_system_ca_bundle(tmp_path, monkeypatch, hub_urlopen):
    monkeypatch.setattr(receipt, 'SYSTEM_CA_BUNDLE', str(tmp_path/'missing.pem'), raising=False)

    with pytest.raises(ValueError, match='HUB_EVIDENCE_UNAVAILABLE'):
        receipt.fresh_hub(SID, WINDOWS)
    hub_urlopen.assert_not_called()


def test_planted_clean_uuid_beside_real_session_cannot_verify_or_finalize(tmp_path):
    image, activity, send = fixture(tmp_path)
    path = record(tmp_path, image, activity, send)
    row = json.loads(path.read_text())
    fake_id = '99999999-8888-7777-6666-555555555555'
    planted = session_path(tmp_path).with_name(fake_id+'.jsonl')
    planted.write_text(session_path(tmp_path).read_text().replace(SID, fake_id))
    # Recompute the old receipt's derived fields exactly as a colluding child could.
    row['provider_session_id'] = fake_id
    row['evidence_sha256'] = receipt.digest({
        'run': send['runId'], 'session': fake_id, 'images': row['image_sha256'],
        'findings': row['findings'], 'user_timestamp': '2099-01-01T00:00:01Z',
        'answer': activity['items'][1]['text'],
    })
    path.write_text(json.dumps(row))
    with pytest.raises(ValueError):
        receipt.verify(tmp_path, row, planted, read_thread=live_read(tmp_path), read_hub=live_hub(tmp_path))
    with pytest.raises(ValueError, match='no frames were read'):
        receipt.policy.check(tmp_path, '/absent', [planted], read_thread=live_read(tmp_path), read_hub=live_hub(tmp_path))


@pytest.mark.parametrize('mutation', ['none', 'wrong_session', 'wrong_model', 'key_auth', 'error_status',
                                      'outside_window', 'extra_request', 'duplicate_request', 'unavailable'])
def test_hub_binding_refuses_missing_mismatched_or_inconsistent_rows(tmp_path, mutation):
    image, activity, send = fixture(tmp_path)
    path = record(tmp_path, image, activity, send)
    row = json.loads(path.read_text())
    hub = json.loads((tmp_path/'hub.json').read_text())
    if mutation == 'none': hub = []
    if mutation == 'wrong_session': hub[0]['session_id'] = '99999999-8888-7777-6666-555555555555'
    if mutation == 'wrong_model': hub[0]['model'] = 'wrong'
    if mutation == 'key_auth': hub[0]['auth_type'] = 'api_key'
    if mutation == 'error_status': hub[0]['status_code'] = 401
    if mutation == 'outside_window': hub[0]['ts'] = '2099-01-01 00:00:05.000'
    if mutation == 'extra_request': hub.append({**hub[0], 'request_id': 'extra'})
    if mutation == 'duplicate_request': hub.append(hub[0])
    (tmp_path/'hub.json').write_text(json.dumps(hub))
    if mutation == 'unavailable': (tmp_path/'hub.json').rename(tmp_path/'hub-unavailable.json')
    with pytest.raises((ValueError, OSError)):
        receipt.verify(tmp_path, row, session_path(tmp_path), read_thread=live_read(tmp_path), read_hub=live_hub(tmp_path))
    with pytest.raises(ValueError, match='no frames were read'): check(tmp_path)


def test_a_single_planted_uuid_still_needs_immutable_matching_hub_identity(tmp_path):
    image, activity, send = fixture(tmp_path)
    path = record(tmp_path, image, activity, send)
    row = json.loads(path.read_text())
    original = session_path(tmp_path)
    fake_id = '99999999-8888-7777-6666-555555555555'
    planted = original.with_name(fake_id+'.jsonl')
    # Simulate a replacement, not just an additional file. Hub still binds the original UUID.
    original.rename(original.with_suffix('.retained'))
    planted.write_text(original.with_suffix('.retained').read_text().replace(SID, fake_id))
    with pytest.raises(ValueError, match='hub session'):
        receipt.verify(tmp_path, row, planted, read_thread=live_read(tmp_path), read_hub=live_hub(tmp_path))


@pytest.mark.parametrize('edge', ['requestedAt', 'completedAt'])
def test_saved_window_cannot_escape_fresh_thread_envelope(tmp_path, edge):
    image, activity, send = fixture(tmp_path)
    if edge == 'requestedAt': activity['recentRuns'][0][edge] = '2000-01-01T00:00:00Z'
    else: activity['recentRuns'][0][edge] = '2100-01-01T00:00:00Z'
    with pytest.raises(ValueError): record(tmp_path, image, activity, send)


def test_image_id_substring_is_not_an_exact_prompt_identifier(tmp_path):
    image, activity, send = fixture(tmp_path)
    send['attachments'][0]['image_id'] = IMAGE_ID[:-1]
    with pytest.raises(ValueError, match='exact ordered opaque'):
        record(tmp_path, image, activity, send)


def test_extra_empty_session_is_ambiguous_even_outside_run_window(tmp_path):
    image, activity, send = fixture(tmp_path)
    extra = session_path(tmp_path).with_name('99999999-8888-7777-6666-555555555555.jsonl')
    extra.write_text('')
    with pytest.raises(ValueError, match='only one session'): record(tmp_path, image, activity, send)


def test_second_session_appearing_during_hub_read_revokes_evidence(tmp_path):
    image, activity, send = fixture(tmp_path)
    record(tmp_path, image, activity, send)
    row = json.loads(next((tmp_path/'helper-receipts').glob('*.json')).read_text())
    def changed_hub(session_id, windows):
        session_path(tmp_path).with_name('99999999-8888-7777-6666-555555555555.jsonl').write_text('')
        return live_hub(tmp_path)(session_id, windows)
    with pytest.raises(ValueError, match='only one session'):
        receipt.verify(tmp_path, row, session_path(tmp_path), read_thread=live_read(tmp_path), read_hub=changed_hub)


def test_replan_during_hub_read_cannot_earn_the_new_run(tmp_path):
    image, activity, send = fixture(tmp_path)
    path = record(tmp_path, image, activity, send)
    row = json.loads(path.read_text())
    def replanned_hub(session_id, windows):
        result = live_hub(tmp_path)(session_id, windows)
        receipt.policy.begin(tmp_path)
        receipt.policy.admit(tmp_path, [image])
        return result
    with pytest.raises(ValueError, match='run changed'):
        receipt.verify(tmp_path, row, session_path(tmp_path), read_thread=live_read(tmp_path), read_hub=replanned_hub)
