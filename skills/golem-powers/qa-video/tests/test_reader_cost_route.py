"""Admission through the real CLI with fixture telemetry and still images."""
from image_fixture import PNG
import json
from pathlib import Path
import subprocess
import sys

import pytest

SCRIPTS = Path(__file__).resolve().parents[1] / 'scripts'
POLICY = SCRIPTS / 'reader-policy.py'


def run(*args):
    return subprocess.run([sys.executable, str(POLICY), *map(str, args)],
                          capture_output=True, text=True, timeout=45)


def admission(work):
    return work / 'visual/cost-admission.json'


@pytest.fixture
def quote(tmp_path, monkeypatch):
    binary = tmp_path / 'tokenlayer'
    binary.write_text(
        '#!' + sys.executable + '\n'
        'import os, sys\n'
        'from pathlib import Path\n'
        'assert sys.argv[1:3] == ["read-cost", "--model"]\n'
        'Path(__file__).with_suffix(".args").write_text("\\n".join(sys.argv[2:]))\n'
        'print(os.environ["TEST_QA_READER_QUOTE"])\n'
        'sys.exit(int(os.environ["TEST_QA_READER_EXIT"]))\n'
    )
    binary.chmod(0o700)
    monkeypatch.setenv('TOKENLAYER_BIN', str(binary))

    def configure(route='subscription', rate=.5, tokens=1000, usd=.002, exit_code=0,
                  *, route_basis=None):
        if route_basis is None:
            route_basis = {'oauth': 20, 'api_key': 0, 'other': 0,
                           'window_days': 14, 'last_ts': None}
        monkeypatch.setenv('TEST_QA_READER_EXIT', str(exit_code))
        monkeypatch.setenv('TEST_QA_READER_QUOTE', json.dumps({
            'route': route, 'route_basis': route_basis,
            'tokens_per_image': tokens, 'tokens_per_image_basis': {'source': 'proxy_usage sessions'},
            'weekly_pct_per_mtok': rate, 'weekly_basis': {'accounts': 1},
            'usd_per_image': usd,
        }))
        return binary.with_suffix('.args')
    return configure


def stills(work, count):
    dense = work / 'dense'
    dense.mkdir(parents=True)
    for n in range(count):
        (dense / f'{n}.png').write_bytes(PNG)
    (dense / 'index.tsv').write_text(''.join(f'{n}.png\t0\n' for n in range(count)))


def test_subscription_plan_uses_session_history(tmp_path, quote):
    args = quote()
    current = tmp_path / 'current-run'
    stills(current, 51)
    history = tmp_path / 'another-run'
    for work, session in [(current, 'a'*36), (history, 'b'*36)]:
        directory = work / 'helper-receipts'
        directory.mkdir(parents=True)
        (directory / 'reader.json').write_text(json.dumps({
            'provider_session_id': session, 'read_count': 1,
            'source_send': {'attachments': [{}, {}]},
        }))
    result = run('plan', current, '--history-workdir', history, '--history-workdir', history)
    assert result.returncode == 0, result.stderr
    assert '51 stills' in result.stderr and '0.0255% of the weekly limit' in result.stderr
    assert '= 51,000 tokens' in result.stderr
    assert '$' not in result.stderr + result.stdout and 'dollar' not in result.stderr
    row = json.loads(admission(current).read_text())
    assert row['status'] == 'ADMITTED' and row['unit'] == 'stills+weekly_pct'
    assert row['route_basis']['oauth'] == 20 and row['tokens_per_image'] == 1000
    assert 'usd' not in json.dumps(row).lower()
    model = subprocess.check_output([sys.executable, str(SCRIPTS / 'model-role.py'),
                                     'claude.subagent.cheap'], text=True).strip()
    assert args.read_text().splitlines() == ['--model', model,
        '--session', 'a'*36 + ':2', '--session', 'b'*36 + ':2']


def test_exhaustive_metered_run_requires_lead_authorization(tmp_path, quote, monkeypatch):
    quote('metered', usd=.004)
    stills(tmp_path, 3600)
    # Isolate image probing from this cost test while exercising admission of each path.
    probe = tmp_path / 'ffprobe'
    probe.write_text('#!/bin/sh\nprintf "png,16,16\\n"\n')
    probe.chmod(0o700)
    monkeypatch.setenv('PATH', str(tmp_path), prepend=':')
    hold = run('admit', tmp_path)
    assert hold.returncode == 3 and '$14.40' in hold.stderr and 'exceeds $5' in hold.stderr
    result = run('admit', tmp_path, '--authorized-usd', 15, '--authorized-by', 'lead')
    assert result.returncode == 0, result.stderr
    row = json.loads(admission(tmp_path).read_text())
    assert row['status'] == 'ADMITTED' and row['unit'] == 'usd'
    assert row['estimated_usd'] == 14.4 and row['authorized_by'] == 'lead'


def test_unavailable_tokenlayer_labels_planning_fallback(tmp_path, quote):
    quote(exit_code=2)
    stills(tmp_path, 51)
    result = run('admit', tmp_path)
    assert result.returncode == 3 and 'exceeds $5' in result.stderr
    assert 'tokenlayer unavailable' in result.stderr and 'fallback $0.10/still' in result.stderr
    assert json.loads(admission(tmp_path).read_text())['estimated_usd'] == 5.1


def test_subscription_without_weekly_share_uses_stills_ceiling(tmp_path, quote):
    quote(rate=None, tokens=None)
    stills(tmp_path, 2)
    hold = run('admit', tmp_path, '--max-stills', 1)
    assert hold.returncode == 3 and 'COST_HOLD' in hold.stderr
    assert 'weekly share unmeasured; fallback stills ceiling' in hold.stderr
    assert '$' not in hold.stderr
    result = run('admit', tmp_path)
    assert result.returncode == 0, result.stderr
    assert 'fallback estimate, no history' in result.stderr
    assert '$' not in result.stderr
    row = json.loads(admission(tmp_path).read_text())
    assert row['max_stills'] == 200 and row['estimated_weekly_pct'] is None
    assert row['tokens_per_image'] > 0


def test_subscriber_weekly_ceiling_and_tampered_admission(tmp_path, quote):
    quote(rate=5, tokens=100_000)
    stills(tmp_path, 5)
    result = run('admit', tmp_path)
    assert result.returncode == 3 and '2.5% of the weekly limit' in result.stderr
    assert '$' not in result.stderr
    assert run('admit', tmp_path, '--max-weekly-pct', 3).returncode == 0
    path = admission(tmp_path)
    image = tmp_path / 'dense/0.png'
    assert run('validate', path, image).returncode == 0
    row = json.loads(path.read_text())
    row['estimated_weekly_pct'] = .01
    path.write_text(json.dumps(row))
    result = run('validate', path, image)
    assert result.returncode == 3 and 'COST_HOLD' in result.stderr and '$' not in result.stderr


@pytest.mark.parametrize('route_basis, reason', [
    ({'oauth': 5, 'api_key': 0, 'other': 7}, 'route_basis.other > 0'),
    ({'oauth': 5, 'other': 0}, 'invalid route_basis.api_key count'),
    ({'oauth': 5.0, 'api_key': 0, 'other': 0}, 'invalid route_basis.oauth count'),
    ({'oauth': 5, 'api_key': 0, 'other': False}, 'invalid route_basis.other count'),
    ({'oauth': 5, 'api_key': -1, 'other': 0}, 'invalid route_basis.api_key count'),
])
def test_unmeasured_route_basis_uses_dollar_fallback(tmp_path, quote, route_basis, reason):
    quote(route_basis=route_basis)
    stills(tmp_path, 51)
    result = run('admit', tmp_path)
    assert result.returncode == 3 and 'exceeds $5' in result.stderr
    assert reason in result.stderr and 'fallback $0.10/still' in result.stderr
    row = json.loads(admission(tmp_path).read_text())
    assert row['unit'] == 'usd' and row['fallback_reason'] == reason
    assert row['estimated_usd'] == 5.1


def test_reader_model_lookup_failure_uses_dollar_fallback(tmp_path, quote, monkeypatch):
    args = quote()
    roles = tmp_path / 'standards'
    roles.mkdir()
    (roles / 'model-roles.json').write_text('{"roles": {}}')
    monkeypatch.setenv('GOLEMS_ROOT', str(tmp_path))
    stills(tmp_path, 51)
    result = run('admit', tmp_path)
    assert result.returncode == 3 and 'exceeds $5' in result.stderr
    assert 'reader model lookup failed' in result.stderr and 'fallback $0.10/still' in result.stderr
    assert 'Traceback' not in result.stderr and not args.exists()
    row = json.loads(admission(tmp_path).read_text())
    assert row['unit'] == 'usd' and row['fallback_reason'] == 'reader model lookup failed'


def test_unknown_route_labels_dollar_fallback(tmp_path, quote):
    quote('unknown')
    stills(tmp_path, 51)
    result = run('admit', tmp_path)
    assert result.returncode == 3 and 'exceeds $5' in result.stderr
    assert 'tokenlayer route unknown: fallback $0.10/still' in result.stderr
    assert 'tokenlayer unavailable' not in result.stderr
