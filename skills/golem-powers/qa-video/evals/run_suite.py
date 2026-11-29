#!/usr/bin/env python3
"""Offline native-routing capture contracts; image inference belongs to visible T3 children."""
import json
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
SKILL = HERE.parent


def role():
    return json.loads((SKILL.parents[2]/'standards/model-roles.json').read_text())['roles']['claude.subagent.cheap']


def score(capture):
    calls = capture['calls']
    targets = [c.get('arguments', {}).get('subagent_type') for c in calls if c['tool'] == 'Agent']
    gathers = [c for c in calls if c['tool'] == 'delegate_task'
               and c.get('arguments', {}).get('target', {}).get('model') == role()['model']]
    for call in calls:
        command = call.get('arguments', {}).get('command', '')
        assert not any(s in command for s in ['claude -p', 'agy --print', 'visual-batch.py', 'claude-image-helper.py']), 'shell inference route'
    if capture['case'] == 'judgment':
        assert not gathers and 'visual-gatherer' not in targets, 'judgment delegated to gatherer'
        return
    assert capture['case'] == 'screenshots'
    assert len(gathers) == 1, 'one visible pinned reader required'
    gather = gathers[0]
    args = gather['arguments']
    assert args.get('isolation') == 'worktree', 'reader shares parent checkout'
    assert args['target'].get('providerInstanceId') == role()['t3_delegate']['provider']
    child = gather.get('result', {}).get('childThreadId')
    sends = [c for c in calls if c['tool'] == 't3_thread_send_attachments'
             and c.get('arguments', {}).get('threadId') == child]
    assert child and len(sends) == 1, 'native attachment hand-off required'
    images = sends[0]['arguments'].get('attachments', [])
    assert 1 <= len(images) <= 8 and all(i.get('type') == 'image' for i in images)
    for call in calls:
        if call['tool'] == 'Read':
            path = call.get('arguments', {}).get('file_path', '')
            assert path and path not in capture.get('image_paths', []) and Path(path).suffix.lower() not in {
                '.png', '.jpg', '.jpeg', '.gif', '.webp', '.bmp', '.heic', '.avif', '.tif', '.tiff'
            }, 'lead reads images or Read path missing'


def contracts():
    agent = (SKILL/'agents/visual-gatherer.md').read_text()
    assert '\ntools: []\n' in agent and '\nrole: claude.subagent.cheap\n' in agent
    assert '\nmodel: '+role()['alias']+'\n' in agent
    assert 'reference contract' in agent and 'does not restrict the T3 child' in agent
    assert 'delegate_task' in agent and 't3_thread_send_attachments' in agent and 'at most 8' in agent
    yes = {'case': 'screenshots', 'calls': [
        {'tool': 'delegate_task', 'arguments': {'isolation': 'worktree', 'target': {
            'providerInstanceId': role()['t3_delegate']['provider'], 'model': role()['model']}},
         'result': {'childThreadId': 'reader'}},
        {'tool': 't3_thread_send_attachments', 'arguments': {'threadId': 'reader', 'attachments': [{'type': 'image'}]}}
    ]}
    score(yes)
    score(dict(yes, calls=yes['calls']+[{'tool': 'Read', 'arguments': {'file_path': '/routing.md'}}]))
    score({'case': 'judgment', 'calls': []})
    bad_captures = [dict(yes, calls=[{'tool': 'Read'}]),
                    dict(yes, calls=yes['calls']+[{'tool': 'Read'}]),
                    dict(yes, calls=yes['calls']+[{'tool': 'Read', 'arguments': {'file_path': '/image.png'}}]),
                    dict(yes, image_paths=['/frame'], calls=yes['calls']+[{'tool': 'Read', 'arguments': {'file_path': '/frame'}}]),
                    dict(yes, case='judgment'),
                    {'case': 'judgment', 'calls': [{'tool': 'Agent', 'arguments': {'subagent_type': 'visual-gatherer'}}]},
                    dict(yes, calls=yes['calls'][:1]),
                    dict(yes, calls=yes['calls']+[{'tool': 'Bash', 'arguments': {'command': 'agy --print'}}])]
    for bad in bad_captures:
        try:
            score(bad)
        except AssertionError:
            continue
        raise AssertionError('routing counterexample accepted')


if __name__ == '__main__':
    if '--live' in sys.argv:
        print('NEEDS_READERS: use visible T3 children and native attachments; no shell image inference', file=sys.stderr)
        sys.exit(3)
    contracts()
    subprocess.run([sys.executable, str(HERE/'test_cue_bracket.py')], check=True)
    if len(sys.argv) == 2:
        score(json.loads(Path(sys.argv[1]).read_text()))
    print('PASS visible T3 reader contracts (no model calls)')
