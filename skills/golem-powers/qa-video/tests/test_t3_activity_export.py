"""Public synthetic replay of MCP activity shape; never a live-read claim."""
import copy
import json
from pathlib import Path

import pytest

from test_t3_read_receipt import fixture, record, check, trusted_parent


@pytest.mark.parametrize('kind', ['reasoning', 'system_notice'])
def test_non_evidence_items_do_not_discard_proven_reads(tmp_path, kind):
    image, activity, send = fixture(tmp_path)
    item = json.loads((Path(__file__).parent/'fixtures/t3-reasoning-item.json').read_text())
    item['type'] = kind
    activity['items'].insert(1, item)
    record(tmp_path, image, activity, send)
    check(tmp_path)


@pytest.mark.parametrize('missing', ['user_message', 'assistant_message'])
def test_reasoning_cannot_replace_required_evidence(tmp_path, missing):
    image, activity, send = fixture(tmp_path)
    activity['items'] = [i for i in activity['items'] if i['type'] != missing]
    activity['items'].append({'runId': 'r', 'type': 'reasoning', 'text': 'blue rectangle'})
    message = 'fresh message differs' if missing == 'user_message' else 'fresh response differs'
    with pytest.raises(ValueError, match=message):
        record(tmp_path, image, activity, send)


def pages(activity):
    result = []
    for position, item in enumerate(activity['items']):
        result.append({**copy.deepcopy(activity), 'items': [{**item, 'position': position}],
                       'earlierPosition': None if position == 0 else position - 1,
                       'nextPosition': position, 'hasMore': position == 0})
    return result


def test_record_accepts_complete_mcp_pages(tmp_path):
    image, activity, send = fixture(tmp_path)
    record(tmp_path, image, [{'structuredContent': p} for p in pages(activity)], send)
    check(tmp_path)


@pytest.mark.parametrize('bad', ['missing_first', 'missing_last', 'duplicate', 'wrong_thread', 'changed_runs', 'gap', 'truncated'])
def test_incomplete_or_inconsistent_mcp_pages_refused(tmp_path, bad):
    image, activity, send = fixture(tmp_path)
    export = pages(activity)
    if bad == 'missing_first': export = export[1:]
    if bad == 'missing_last': export = export[:1]
    if bad == 'duplicate': export.insert(1, copy.deepcopy(export[0]))
    if bad == 'wrong_thread': export[1]['thread']['threadId'] = 'other'
    if bad == 'changed_runs': export[1]['recentRuns'][0]['model'] = 'other'
    if bad == 'gap': export[1]['items'][0]['position'] = 3
    if bad == 'truncated': export[1]['items'][0]['textTruncated'] = True
    message = {'missing_first': 'must start at afterPosition=-1',
               'missing_last': 'complete activity pages',
               'duplicate': 'pages missing, repeated or out of order',
               'wrong_thread': 'thread or run metadata changed',
               'changed_runs': 'thread or run metadata changed',
               'gap': 'pages missing, repeated or out of order',
               'truncated': 'truncation'}[bad]
    with pytest.raises(ValueError, match=message):
        record(tmp_path, image, export, send)


@pytest.mark.parametrize('kind', [
    'command_execution', 'file_change', 'dynamic_tool', 'subagent',
    'mcp_tool_call', 'mcp_tool_result', 'web_search', 'web_fetch',
    'tool_call', 'tool_use', 'tool_result', 'unknown_future_type',
])
def test_execution_and_unknown_activity_refused(tmp_path, kind):
    image, activity, send = fixture(tmp_path)
    activity['items'].append({'runId': send['runId'], 'type': kind})
    with pytest.raises(ValueError, match='unknown activity'):
        record(tmp_path, image, activity, send)


@pytest.mark.parametrize('paged', [False, True])
def test_export_thread_must_match_send(tmp_path, paged):
    image, activity, send = fixture(tmp_path)
    activity['thread']['threadId'] = 'other'
    export = pages(activity) if paged else activity
    with pytest.raises(ValueError, match='activity thread differs from send'):
        record(tmp_path, image, export, send)
