"""Public synthetic replay of MCP activity shape; never a live-read claim."""
import copy
import json
from pathlib import Path

import pytest

from test_t3_read_receipt import fixture, record, check, trusted_parent


@pytest.mark.parametrize('kind', ['reasoning', 'future_non_evidence'])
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
    activity['items'].append({'type': 'reasoning', 'text': 'blue rectangle'})
    with pytest.raises(ValueError):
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
    with pytest.raises(ValueError):
        record(tmp_path, image, export, send)
