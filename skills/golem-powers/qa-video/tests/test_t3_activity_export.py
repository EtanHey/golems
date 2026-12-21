"""Paged T3 activity reads: complete, ordered and allowlisted, or refused.

These pages come from the authoritative T3 read (`FakeT3` here), never from a
file the judge saved; the receipt takes no saved-activity input at all.
"""
import copy
import json
from pathlib import Path

import pytest

from test_t3_read_receipt import fixture, record, check, edit_t3, trusted_parent


def pages(activity):
    result = []
    for position, item in enumerate(activity['items']):
        result.append({**copy.deepcopy(activity), 'items': [{**item, 'position': position}],
                       'earlierPosition': None if position == 0 else position - 1,
                       'nextPosition': position, 'hasMore': position < len(activity['items']) - 1})
    return result


def paged(tmp_path, change=None):
    def convert(state):
        export = pages(state['activity']['child'])
        if change:
            export = change(export)
        state['activity']['child'] = [{'structuredContent': p} for p in export]
    edit_t3(tmp_path, convert)


@pytest.mark.parametrize('kind', ['reasoning', 'system_notice'])
def test_non_evidence_items_do_not_discard_proven_reads(tmp_path, kind):
    window = fixture(tmp_path)
    item = json.loads((Path(__file__).parent/'fixtures/t3-reasoning-item.json').read_text())
    item.update(type=kind, runId='r')
    def change(state):
        state['activity']['child']['items'].insert(5, item)
        state['activity']['child']['thread']['itemCount'] = 8
        state['threads']['child']['thread']['itemCount'] = 8
    edit_t3(tmp_path, change)
    record(tmp_path, window)
    check(tmp_path)


def test_record_accepts_complete_mcp_pages(tmp_path):
    window = fixture(tmp_path)
    paged(tmp_path)
    record(tmp_path, window)
    check(tmp_path)


def drop_first(export): return export[1:]
def keep_first(export): return export[:1]
def duplicate(export): export.insert(1, copy.deepcopy(export[0])); return export
def wrong_thread(export): export[1]['thread']['threadId'] = 'other'; return export
def changed_runs(export): export[1]['recentRuns'][0]['model'] = 'other'; return export
def gap(export): export[1]['items'][0]['position'] = 3; return export


@pytest.mark.parametrize('bad, message', [
    (drop_first, 'must start at afterPosition=-1'),
    (keep_first, 'complete activity pages'),
    (duplicate, 'pages missing, repeated or out of order'),
    (wrong_thread, 'thread or run metadata changed'),
    (changed_runs, 'thread or run metadata changed'),
    (gap, 'pages missing, repeated or out of order'),
])
def test_incomplete_or_inconsistent_mcp_pages_refused(tmp_path, bad, message):
    window = fixture(tmp_path)
    paged(tmp_path, bad)
    with pytest.raises(ValueError, match=message):
        record(tmp_path, window)


@pytest.mark.parametrize('kind', [
    'command_execution', 'file_change', 'dynamic_tool', 'subagent',
    'mcp_tool_call', 'mcp_tool_result', 'web_search', 'web_fetch',
    'tool_call', 'tool_use', 'tool_result', 'unknown_future_type',
])
def test_execution_and_unknown_activity_refused(tmp_path, kind):
    window = fixture(tmp_path)
    def change(state):
        state['activity']['child']['items'].append({'runId': 'r', 'type': kind})
        state['activity']['child']['thread']['itemCount'] = 8
        state['threads']['child']['thread']['itemCount'] = 8
    edit_t3(tmp_path, change)
    with pytest.raises(ValueError, match='unknown activity'):
        record(tmp_path, window)


def test_workspace_preparation_must_be_the_exact_service_record(tmp_path):
    window = fixture(tmp_path)
    edit_t3(tmp_path, lambda s: s['activity']['child']['items'][1].update(text='$ arbitrary agent command'))
    with pytest.raises(ValueError, match='unknown activity'):
        record(tmp_path, window)
