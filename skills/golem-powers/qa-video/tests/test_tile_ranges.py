"""Tile ranges written as "tile 0 to tile 9", and readers that echo the question.

Synthetic findings only; no reader is started.
"""
from argparse import Namespace
import importlib.util
import json
from pathlib import Path

import pytest

from image_fixture import PNG

SKILL = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location('tile_ranges_batch', SKILL / 'scripts/visual-batch.py')
batch = importlib.util.module_from_spec(spec)
spec.loader.exec_module(batch)


def check(finding, count):
    return batch.validate(dict(sheet='s', finding=finding, fatal='', ok=True), count)


@pytest.mark.parametrize('finding', [
    'From tile 0 to tile 19 the bars scroll left.',
    'from frame 2 to frame 5 the dialog opens',
    'Tile #3 to tile #7 show the menu.',
])
def test_repeated_noun_range_is_read(finding):
    item = check(finding, 20)
    assert item['state'] == 'READ', item['cause']


@pytest.mark.parametrize('finding,cause', [
    ('tile 20 shows the end', 'out-of-bounds'),
    ('From tile 0 to tile 20 the bars move', 'out-of-bounds'),
    ('From tile 9 to tile 2 it reverses', 'unparseable'),
    ('From tile 0 to frame 9 it moves', 'unparseable'),
    ('frame 2 to tile 5', 'unparseable'),
    ('tile -1 is blank', 'out-of-bounds'),
    ('From tile -1 to tile 2 it moves', 'out-of-bounds'),
])
def test_bad_range_is_refused(finding, cause):
    item = check(finding, 20)
    assert item['state'] == 'INVALID' and item['cause'].startswith(cause), item


def test_missing_tile_count_is_refused(tmp_path):
    sheet = tmp_path / 'sheet_000.jpg'
    sheet.write_bytes(PNG)
    # A tile is missing from the ledger and there is no index, so no count.
    (tmp_path / 'frames.tsv').write_text('sheet_000.jpg\t0\nsheet_000.jpg\t1\nsheet_000.jpg\t3\n')
    count = batch.tile_counts(None, [str(sheet.resolve())]).get(str(sheet.resolve()))
    assert count is None
    assert batch.bounded_question('facts', count) == 'facts'
    item = check('From tile 0 to tile 2 it moves', count)
    assert item['state'] == 'FAILED' and item['cause'] == 'tile count unavailable'


def echo(sheet, question, count):
    return f'{sheet}: {question} Tile {count - 1} shows the end.'


@pytest.mark.parametrize('count', [1, 2, 20])
def test_retry_question_echo_is_read(count):
    questions = []

    def read(question, timeout):
        questions.append(question)
        if len(questions) == 1:
            return dict(sheet='s', finding='NOT DETERMINED', fatal='', ok=False, cause='timeout')
        return dict(sheet='s', finding=echo('s', question, count), fatal='', ok=True)

    item = batch.retry_read(read, 'facts', count, 10, 10, clock=lambda: 0,
                            sleep=lambda delay: None, jitter=lambda: 0)
    assert item['state'] == 'READ' and item['attempts'] == 2, item['cause']
    assert questions[0] == questions[1] == batch.bounded_question('facts', count)
    assert f'0..{count - 1}.' in questions[1]


def test_first_question_echo_is_read(tmp_path, monkeypatch):
    counts = {'sheet_a.png': 1, 'sheet_b.png': 2, 'sheet_c.png': 20}
    sheets = tmp_path / 'sheets'
    sheets.mkdir()
    for name in counts:
        (sheets / name).write_bytes(PNG)
    (sheets / 'index.tsv').write_text(''.join(
        f'{name}\t0\t1\t{count}\tcue\n' for name, count in counts.items()))
    asked = {}

    def read(helper, question, timeout, sheet, model, work, **kwargs):
        count = counts[Path(sheet).name]
        asked[Path(sheet).name] = question
        return dict(sheet=sheet, finding=echo(sheet, question, count), fatal='', ok=True)

    monkeypatch.setattr(batch, 'read_sheet', read)
    work = tmp_path / 'work'
    args = Namespace(workdir=work, budget_seconds=10, concurrency=1, timeout=90,
                     helper=SKILL / 'scripts/visual-gather.py', question='facts',
                     model='fixture-model')
    paths = [str((sheets / name).resolve()) for name in counts]
    assert batch.run(args, paths) == 0
    rows = [json.loads(line) for line in (work / 'visual/findings.jsonl').read_text().splitlines()]
    # One READ row per sheet: an echo refused on the first try and rescued by
    # the retry would leave an INVALID row first.
    assert sorted((Path(row['sheet']).name, row['state']) for row in rows) == [
        (name, 'READ') for name in sorted(counts)]
    for name, count in counts.items():
        assert asked[name] == batch.bounded_question('facts', count)
        assert f'0..{count - 1}.' in asked[name]


def run_batch(tmp_path, monkeypatch, replies, image=PNG, question='facts'):
    # One 20-tile sheet with a valid index and ledger, read through run().
    sheets = tmp_path / 'sheets'
    sheets.mkdir()
    (sheets / 'sheet_000.png').write_bytes(image)
    (sheets / 'index.tsv').write_text('sheet_000.png\t0\t1\t20\tcue\n')
    (sheets / 'frames.tsv').write_text(''.join(f'sheet_000.png\t{tile}\n' for tile in range(20)))
    asked = []

    def read(helper, question, timeout, sheet, model, work, **kwargs):
        asked.append(question)
        reply = replies[len(asked) - 1](question)
        return dict(sheet=sheet, finding=f'Coverage: 1/1; complete;\n{sheet}: {reply}',
                    fatal='', ok=True)

    monkeypatch.setattr(batch, 'read_sheet', read)
    work = tmp_path / 'work'
    args = Namespace(workdir=work, budget_seconds=10, concurrency=1, timeout=90,
                     helper=SKILL / 'scripts/visual-gather.py', question=question,
                     model='fixture-model')
    code = batch.run(args, [str((sheets / 'sheet_000.png').resolve())])
    return code, json.loads((work / 'visual/summary.json').read_text()), asked


def only_question(question):
    return question


def real_read(question):
    return question + ' Tile 4 shows the menu open.'


def test_echo_only_then_real_read_is_read(tmp_path, monkeypatch):
    code, summary, asked = run_batch(tmp_path, monkeypatch, [only_question, real_read])
    assert code == 0 and summary['status'] == 'COMPLETE', summary
    [sheet] = summary['sheets']
    assert sheet['state'] == 'READ' and sheet['attempts'] == 2
    assert sheet['history'][0]['cause'] == 'reader only repeated the question'


def test_echo_only_twice_allows_no_verdict(tmp_path, monkeypatch):
    # Whitespace differences in the echo do not make it a read.
    code, summary, asked = run_batch(
        tmp_path, monkeypatch, [only_question, lambda q: '  ' + q.replace(' ', '\n ')])
    assert len(asked) == 2
    assert code != 0 and summary['status'] != 'COMPLETE', summary
    assert summary['verdict_allowed'] is False
    assert summary['sheets'][0]['cause'] == 'reader only repeated the question'


def test_numbered_question_echo_blocks_verdict(tmp_path, monkeypatch):
    code, summary, asked = run_batch(
        tmp_path, monkeypatch, [only_question, only_question],
        question='Coverage: 1/1; describe the image')
    assert summary['verdict_allowed'] is False
    assert code != 0 and len(asked) == 2
    assert summary['sheets'][0]['cause'] == 'reader only repeated the question'


def test_numbered_observation_after_echo_counts(tmp_path, monkeypatch):
    def observed(question):
        return question + '\nCoverage: 1/1; Tile 4 shows the menu open.'

    code, summary, asked = run_batch(tmp_path, monkeypatch, [observed, observed])
    assert code == 0 and summary['verdict_allowed'] is True
    assert len(asked) == 1


def test_damaged_sheet_is_held_and_never_read(tmp_path, monkeypatch):
    code, summary, asked = run_batch(tmp_path, monkeypatch, [real_read], image=PNG[:40])
    assert asked == []
    assert code != 0 and summary['status'] == 'COST_HOLD', summary
    assert summary['verdict_allowed'] is False
    assert 'IMAGE_ADMISSION_FAILED' in summary['cause']


@pytest.mark.parametrize('question,added,state', [
    ('What is visible?', '\nCoverage: The red button is visible.', 'READ'),
    ('What is visible?', '\nCoverage: 1/1; Tile 20 shows a menu.', 'INVALID'),
    ('Coverage: 1/1; complete; describe the image', '', 'INVALID'),
    ('What is visible?\nCoverage: list each observation', '', 'INVALID'),
])
def test_only_the_helper_coverage_line_is_ignored(question, added, state):
    asked = batch.bounded_question(question, 20)
    finding = f'Coverage: 1/1; complete; 0 image findings omitted by output cap.\ns.png: {asked}{added}'
    item = batch.validate({'sheet': 's.png', 'finding': finding, 'fatal': '', 'ok': True}, 20, asked)
    assert item['state'] == state, item
