from ast import literal_eval
from pathlib import Path
ROOT = Path(__file__).resolve().parents[2]
SKILLS = ROOT / 'skills/golem-powers'

def test_visual_proof_template_matches_parser_fields():
    parser = (SKILLS / 'pr-loop/scripts/visual-proof-check.mjs').read_text()
    fields = literal_eval(parser.split('const fields = ', 1)[1].split(';', 1)[0])
    template = (SKILLS / 'pr-loop/references/pr-creation.md').read_text()
    for name in fields:
        assert f'\n{name}:' in template


def test_no_live_cursor_routes_across_fleet_tree():
    """Scan live instruction/runtime surfaces; CURSOR_GUARD_REF replays a Git tree."""
    import os
    import re
    import subprocess
    root = SKILLS.parents[1]
    ref = os.environ.get('CURSOR_GUARD_REF')
    files = subprocess.check_output(['git', 'ls-tree', '-r', '--name-only', ref] if ref else
                                    ['git', 'ls-files'], cwd=root, text=True).splitlines()
    historical = {
        'skills/golem-powers/agent-routing/references/fan-out-head-to-head.md',
        'skills/golem-powers/whats-new/references/changelog-sources.md',
    }
    patterns = [r'["\']?providerInstanceId["\']?:\s*["\']?cursor\b', r'bugbot run', r'@cursor @bugbot',
                r'\bcursor(?:-|\s+)agent(?:[`"\'])?\s+--?', r'cursor_bin.*\bagent\b',
                r'gather\s*=\s*Cursor', r'Cursor gathers', r'cursor:.*delegate_task', r'T3 Cursor child', r'read-only Cursor audit', r'\brun\s+Cursor\s+(?:with|to)\b',
                r'audits → Cursor', r'Cursor miners use', r'--(?:primary-)?judges[ \t]+[a-z,]*cursor']
    errors = []
    for name in files:
        if name in historical or any(part in name.split('/') for part in
                ('evals', 'fixtures', '__tests__', 'tests', 'vendor')):
            continue
        if not (name == 'README.md' or name.startswith(('skills/', 'standards/', 'scripts/repogolem/'))):
            continue
        if not name.endswith(('.md', '.yaml', '.yml', '.sh', '.zsh')):
            continue
        text = subprocess.check_output(['git', 'show', f'{ref}:{name}'], cwd=root, text=True) if ref else (root / name).read_text()
        for line, content in enumerate(text.splitlines(), 1):
            for pattern in patterns:
                if re.search(pattern, content, re.I):
                    errors.append(f'{name}:{line}: {pattern}')
    assert not errors, '\n'.join(errors)
