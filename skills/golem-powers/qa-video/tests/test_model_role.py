"""Exercise the installed reader with synthetic role files."""
import json
import os
from pathlib import Path
import subprocess
import sys

import pytest

READER = Path(__file__).resolve().parents[1] / 'scripts/model-role.py'


def lookup(root, *, override=None, **fields):
    name = 'codex.subagent.mechanical'
    (root / 'standards').mkdir()
    roles = {name: {'model': 'fixture-model', **fields}}
    (root / 'standards/model-roles.json').write_text(json.dumps({'roles': roles}))
    env = dict(os.environ, GOLEMS_ROOT=str(root))
    env.pop('GOLEMS_MODEL_ROLES_ROOT', None)
    if override is not None:
        env['GOLEMS_MODEL_ROLES_ROOT'] = str(override)
    return subprocess.run([sys.executable, READER, name], env=env, capture_output=True, text=True)


def test_candidate_refused_without_explicit_use(tmp_path):
    result = lookup(tmp_path, status='candidate')
    assert result.returncode == 2, result.stdout
    assert not result.stdout
    assert len(result.stderr.splitlines()) == 1 and 'unbenched' in result.stderr


@pytest.mark.parametrize('expiry,reason', [('2000-01-01T00:00:00Z', 'expired'), ('bad', 'invalid model role expires_at')])
def test_expired_or_invalid_role_refused(tmp_path, expiry, reason):
    result = lookup(tmp_path, expires_at=expiry)
    assert result.returncode == 2, result.stdout
    assert not result.stdout
    assert len(result.stderr.splitlines()) == 1 and reason in result.stderr


def test_approved_role_prints_model(tmp_path):
    result = lookup(tmp_path, status='approved', expires_at='2999-01-01T00:00:00+03:00')
    assert result.returncode == 0, result.stderr
    assert result.stdout == 'fixture-model\n'


def test_role_root_takes_precedence(tmp_path):
    override = tmp_path / 'other release'
    (override / 'standards').mkdir(parents=True)
    roles = {'codex.subagent.mechanical': {'model': 'other-model'}}
    (override / 'standards/model-roles.json').write_text(json.dumps({'roles': roles}))
    result = lookup(tmp_path, override=override)
    assert result.returncode == 0, result.stderr
    assert result.stdout == 'other-model\n'


def test_missing_role_root_does_not_fall_back(tmp_path):
    result = lookup(tmp_path, override=tmp_path / 'missing')
    assert result.returncode == 2, result.stdout
    assert not result.stdout
    assert 'missing/standards/model-roles.json' in result.stderr
