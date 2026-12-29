"""Pin handoff.md's route: findings doc, collab line, end the task.

A T3 QA worker once asked for a terminal and the lead's thread id because
handoff.md did not say who wakes whom. These checks keep that route clear.
"""
from pathlib import Path

SKILL = Path(__file__).resolve().parents[1]
DOC = (SKILL/'workflows'/'handoff.md').read_text()


def section(title):
    start = DOC.index(f'## {title}\n')
    end = DOC.find('\n## ', start + 1)
    return DOC[start:] if end == -1 else DOC[start:end]


def test_route_names_who_reports_and_who_dispatches():
    route = section('Who does what')
    for phrase in ('qa-findings.md', 'collab', 'End your task', 'delegate_task', 'absolute path',
                   'thread id your brief gave you', 'Never ask for a terminal'):
        assert phrase in route, phrase


def test_agent_type_table_lists_t3_rows_first():
    rows = [l for l in section('Handoff to Different Agent Types').splitlines()
            if l.startswith('| ') and not l.startswith('| Seat') and not l.startswith('|---')]
    assert [r.split('|')[1].strip() for r in rows] == ['T3 lead', 'T3 worker', 'Any']
