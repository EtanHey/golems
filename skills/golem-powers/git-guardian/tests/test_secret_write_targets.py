"""Real hook subprocess decisions; specimen shell commands are never executed."""
import json
import os
from pathlib import Path
import subprocess
import sys

import pytest


SKILL = Path(__file__).resolve().parents[1]
HOOK = Path(os.environ.get('GUARDIAN_TEST_HOOK', SKILL / 'hooks/pre_tool_use.py'))


@pytest.fixture
def sandbox(tmp_path):
    home = tmp_path / 'owner'
    repo = home / 'Gits' / 'project'
    (repo / '.git').mkdir(parents=True)
    (repo / 'reports').mkdir()
    (repo / 'packet').mkdir()
    (repo / 'dest').mkdir()
    return home, repo


def hook(command, sandbox):
    home, repo = sandbox
    environment = {key: value for key, value in os.environ.items()
                   if key not in {'GIT_GUARDIAN_LIB', 'CLAUDE_WORKER', 'AUTONOMOUS'}
                   and not key.startswith('GIT_')}
    environment['HOME'] = str(home)
    environment['TARGET'] = str(repo / '.env.local')
    result = subprocess.run(
        [sys.executable, str(HOOK)], cwd=repo, env=environment,
        input=json.dumps({'tool_name': 'Bash', 'cwd': str(repo),
                          'tool_input': {'command': command}, 'session_id': 'synthetic-wg1'}),
        capture_output=True, text=True, timeout=10)
    assert result.stderr == ''
    decision = json.loads(result.stdout)
    print(f'rc={result.returncode} decision={json.dumps(decision)}')
    return result.returncode, decision


@pytest.mark.parametrize('command', [
    'cp -R packet dest; python3 tools/redact-secrets.py scan dest',
    'printf \'%s\\n\' "### seat -> @lead DONE: .env.local checked" >> reports/orc-inbox.md',
    "cat >> reports/orc-inbox.md <<'EOF'\nkeys and secrets, .env.local checked\nEOF",
], ids=['packet-copy-scan', 'printf-report', 'heredoc-report'])
def test_reported_nonsecret_targets(sandbox, command):
    assert hook(command, sandbox) == (0, {})


@pytest.mark.parametrize('command', [
    'cp -R packet dest; python3 tools/redact-secrets.py scan dest/*',
    'printf \'%s\\n\' "Proof: printf x > .env.local" >> reports/orc-inbox.md',
    "cat >> reports/orc-inbox.md <<'EOF'\nProof: printf x > .env.local\nEOF",
], ids=['scanner-glob-data', 'quoted-redirect-data', 'heredoc-redirect-data'])
def test_data_is_not_a_write_target(sandbox, command):
    assert hook(command, sandbox) == (0, {})


@pytest.mark.parametrize('dirty', [False, True], ids=['clean', 'dirty'])
def test_forced_worktree_removal_names_lost_work(sandbox, dirty):
    _, repo = sandbox
    target = repo / '.worktrees' / 'skills-w12b-base'
    target.mkdir(parents=True)
    if dirty:
        (target / 'unfinished.txt').write_text('synthetic uncommitted work')
    code, decision = hook('git worktree remove --force .worktrees/skills-w12b-base', sandbox)
    assert code == 2
    assert 'uncommitted work' in decision['reason']
    assert 'secret' not in decision['reason']


@pytest.mark.parametrize('name', ['.env', '.env.local', 'credentials.json', 'secrets.yaml', 'client.pem', 'client.key'])
@pytest.mark.parametrize('shape', ['printf x > {name}', 'printf x >> {name}', 'printf x | tee {name}',
                                   'cp plain {name}', 'mv plain {name}',
                                   "cat > {name} <<'EOF'\nsynthetic\nEOF"])
def test_literal_secret_targets_stay_refused(sandbox, name, shape):
    code, decision = hook(shape.format(name=name), sandbox)
    assert code == 2
    assert 'changing secret files' in decision['reason']
    assert 'git command' not in decision['reason']


@pytest.mark.parametrize('command', [
    'printf x > .e*', 'printf x >> "$TARGET"', 'printf x | tee "$TARGET"',
    'cp plain "$TARGET"', 'mv plain "$TARGET"',
    'TARGET=.env.local; printf x > "$TARGET"',
    'OUT=notes.md; TARGET=.env.local; printf x > "$TARGET"',
    "cat > .e* <<'EOF'\nsynthetic\nEOF",
    "bash -c 'printf x > .env.local'", "eval 'printf x > .env.local'",
])
def test_dynamic_or_executed_secret_targets_stay_refused(sandbox, command):
    code, decision = hook(command, sandbox)
    assert code == 2
    assert decision['decision'] == 'block'


@pytest.mark.parametrize('target', ['.env', '.env.local', 'client.key', 'auth.json', '.mcp.json',
                                    '~/.codex/auth.json', '~/.cli-proxy-api/session.dat'])
@pytest.mark.parametrize('shape', ['printf x > {target}', 'git checkout -- {target}',
                                   'git restore -- {target}', 'git rm -- {target}'])
def test_registry_and_git_secret_targets_are_refused(sandbox, target, shape):
    code, decision = hook(shape.format(target=target), sandbox)
    assert code == 2
    assert 'changing secret files' in decision['reason']


@pytest.mark.parametrize('command', ['git checkout topic', 'git checkout -b new-topic',
                                    'git restore notes.md', 'git rm notes.md',
                                    "echo 'git restore .env.local' >> reports/orc-inbox.md",
                                    'git worktree remove .worktrees/skills-w12b-base',
                                    'git worktree remove -- --force'])
def test_safe_git_and_report_controls(sandbox, command):
    assert hook(command, sandbox) == (0, {})


def test_inherited_safe_value_cannot_hide_a_guarded_assignment(sandbox, monkeypatch):
    monkeypatch.setenv('OUT', 'notes.md')
    code, _ = hook('OUT=.env.local; printf x > "$OUT"', sandbox)
    assert code == 2


def test_known_report_variable_is_not_changed_by_secret_prose(sandbox, monkeypatch):
    monkeypatch.setenv('OUT', 'reports/orc-inbox.md')
    assert hook('printf \'%s\\n\' "checked .env.local" >> "$OUT"', sandbox) == (0, {})


def test_copy_into_variable_directory_keeps_the_source_basename(sandbox, monkeypatch):
    monkeypatch.setenv('OUT', str(sandbox[1] / 'dest'))
    code, _ = hook('cp .env.local "$OUT"', sandbox)
    assert code == 2
    assert hook('cp plain "$OUT"', sandbox) == (0, {})


def test_scanner_name_does_not_taint_variable_copy_target(sandbox, monkeypatch):
    monkeypatch.setenv('PACKET', str(sandbox[1] / 'packet'))
    monkeypatch.setenv('DEST', str(sandbox[1] / 'dest'))
    command = 'cp -R "$PACKET" "$DEST"; python3 tools/redact-secrets.py scan "$DEST"'
    assert hook(command, sandbox) == (0, {})


def test_heredoc_secret_prose_does_not_taint_known_report_target(sandbox, monkeypatch):
    monkeypatch.setenv('OUT', str(sandbox[1] / 'reports/orc-inbox.md'))
    command = "cat >> \"$OUT\" <<'EOF'\nkeys and secrets, .env.local checked\nEOF"
    assert hook(command, sandbox) == (0, {})
