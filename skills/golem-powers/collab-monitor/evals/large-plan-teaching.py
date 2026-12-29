#!/usr/bin/env python3
"""Source-contract regression checks, not behavioral A/B or native delivery proof."""
import argparse
from pathlib import Path


def sections(repo):
    plan = repo / 'skills/golem-powers/large-plan'
    skill = (plan / 'SKILL.md').read_text()
    collab = (plan / 'workflows/collab.md').read_text()
    scaffold = (plan / 'workflows/scaffold.md').read_text()

    def between(text, start, end):
        # A removed section fails closed instead of searching unrelated prose.
        return text.partition(start)[2].partition(end)[0]

    scopes = {
        't3': between(skill, '### T3-native execution (default in T3)', '## At every turn end'),
        'arm': between(collab, '### 4. Arm addressed watches', '### 5. Launch agents'),
        'guard': between(collab, '### WATCH RULE', '### TASK USAGE'),
        'participation': collab.partition('## Participation law')[2],
        'kickoff': between(scaffold, '### Kickoff Prompt:', 'Start now.'),
    }
    return {name: ' '.join(text.split()) for name, text in scopes.items()}


# Literal source requirements pin this repair's teaching contract; these do not
# grade an agent's English response. Case 7 retains the routing/runtime checks.
REQUIRED = {
    't3': {
        # 2026-11-02 ruling: the lead's one name waiter watches the lane collab; no second monitor.
        't3': ('completion notification is the liveness guard', 'one name waiter also watches it', 'no second collab monitor', "Don't relay worker updates into chat",
                # 2026-11-02 refinement: workers end the task; the waiter is awareness only; dispatch on the completion wake.
                'then end your task.', 'for awareness only', "on the child's completion wake", 'never from a waiter-woken turn', 'verify the artifact'),
    },
    'arm': {
        'routing': ('/collab-monitor', 'T3 delegate completions already wake you'),
        'evidence': ('unique ISO timestamp', 'requested artifact before advancing'),
        't3': ('**T3 (default in T3):** arm nothing', 'completion notification is the guard and the dispatch wake', 'for awareness only'),
    },
    'guard': {
        't3': ('completion notification is the guard and the dispatch wake', "beyond the lead's one name waiter", 'for awareness only'),
    },
    'participation': {
        'routing': ('/collab-monitor',),
        'attachment': ('engine-issued mailbox contract',),
        't3': ('no per-child watcher', 'completion notification wakes the lead', 'then ends its task', 'for awareness only'),
    },
    'kickoff': {
        't3': ('Report to <assigned collab path>, not to the lead thread, then end your task.', 'completion notification wakes the lead', 'who owns `watch_pull_request`'),
    },
}
# #1083 wording that the end-the-task refinement replaced (2026-11-02).
FORBIDDEN = ('run --once @<listen-name>', '/loop ', 'tail -n0 -F', 'grep done collab.md', 'Codex uses packaged', 'collab-monitor.sh follow',
             'your final message is the report', 'A child reports in its final message', 'is the guard; arm no monitor')


def failures(texts):
    failed = []
    for scope, requirements in REQUIRED.items():
        for name, fragments in requirements.items():
            if any(fragment not in texts[scope] for fragment in fragments):
                failed.append(f'{scope}:{name}')
        if any(fragment in texts[scope] for fragment in FORBIDDEN):
            failed.append(f'{scope}:obsolete-recipe')
    return failed


# Independent fault scenarios exercise the accepted lifecycle, not just the old
# two string assertions. All mutations are in memory; no live watches are armed.
NEGATIVE_CONTROLS = (
    ('t3', 'completion notification is the liveness guard', 't3'),
    ('t3', 'one name waiter also watches it', 't3'),
    ('arm', 'T3 delegate completions already wake you', 'routing'),
    ('arm', 'completion notification is the guard', 't3'),
    ('arm', 'unique ISO timestamp', 'evidence'),
    ('participation', 'engine-issued mailbox contract', 'attachment'),
    ('participation', 'completion notification wakes the lead', 't3'),
    ('t3', 'then end your task.', 't3'),
    ('t3', 'never from a waiter-woken turn', 't3'),
    ('arm', 'for awareness only', 't3'),
    ('guard', 'completion notification is the guard and the dispatch wake', 't3'),
    ('t3', 'verify the artifact', 't3'),
    ('participation', 'then ends its task', 't3'),
    ('kickoff', 'not to the lead thread', 't3'),
)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--repo', type=Path, default=Path(__file__).resolve().parents[4])
    args = parser.parse_args()
    texts = sections(args.repo)
    failed = failures(texts)
    if failed:
        for name in failed:
            print('FAIL teaching ' + name)
        return 1
    for scope, fragment, name in NEGATIVE_CONTROLS:
        if fragment not in texts[scope]:
            raise RuntimeError(f'negative control missing its target: {scope}:{fragment}')
        mutant = dict(texts, **{scope: texts[scope].replace(fragment, '')})
        if f'{scope}:{name}' not in failures(mutant):
            raise RuntimeError(f'negative control falsely passed: {scope}:{fragment}')
        print(f'PASS negative control {scope}:{name} remove={fragment}')
    # #1083's wording, restored into each scope, must fail the refined contract.
    for scope, old in (('kickoff', 'T3: your final message is the report; its completion notification wakes the lead.'),
                       ('participation', 'A child reports in its final message and appends its status line here'),
                       ('guard', 'the `delegate_task` completion notification is the guard; arm no monitor or liveness watcher.')):
        mutant = dict(texts, **{scope: texts[scope] + ' ' + old})
        assert f'{scope}:obsolete-recipe' in failures(mutant), scope
        print(f'PASS negative control {scope}:pr1083-wording')
    # Old recipe alone must not satisfy the replacement assertions.
    for scope in ('arm',):
        mutant = dict(texts, **{scope: 'collab-monitor/scripts/collab-monitor.sh run --once @<listen-name>'})
        assert f'{scope}:routing' in failures(mutant)
        assert f'{scope}:obsolete-recipe' in failures(mutant)
        print(f'PASS negative control {scope}:obsolete-only')
    print(f'PASS teaching contract; negative_controls={len(NEGATIVE_CONTROLS) + 4}; native delivery untested')
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
