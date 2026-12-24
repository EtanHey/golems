"""Sheets from a real dense pass must validate; bad sheets and answers must not.

ffmpeg renders synthetic recordings and dense-windows.sh makes the sheets. The
fake reader describes each sheet from its own pixels, never from the ledger, so
it reports the black cells that pad a short sheet as a person would. No model.
"""
import importlib.util
import json
import os
from pathlib import Path
import re
import subprocess
import sys

import pytest

SCRIPTS = Path(__file__).resolve().parents[1] / 'scripts'
BATCH = SCRIPTS / 'visual-batch.py'
spec = importlib.util.spec_from_file_location('dense_validation', BATCH)
batch = importlib.util.module_from_spec(spec)
spec.loader.exec_module(batch)

READER = r'''import re, subprocess, sys
from pathlib import Path
sheet = sys.argv[-1]
cells = subprocess.run(['ffmpeg', '-v', 'error', '-i', sheet, '-vf', 'scale=5:4:flags=area,format=gray',
                        '-f', 'rawvideo', '-'], stdout=subprocess.PIPE, check=True).stdout
assert len(cells) == 20
shown = max((i + 1 for i, level in enumerate(cells) if level > 24), default=0)
answer = Path(__file__).with_name('answer.txt')
if answer.exists():
    text = answer.read_text()
else:
    text = f'Tiles 0-{shown-1}: panel open, cursor over Save.' if shown > 1 else 'Tile 0: panel open.' if shown else ''
    if shown < 20:
        cited = f's {shown}-19' if shown < 19 else ' 19'
        forms = ['Tile{}: black.', 'Tile{} blank (no frame).', 'The remaining cells (tile{}) are empty.',
                 'Tile{}: black padding.']
        number = int(re.search(r'sheet_(\d+)', sheet)[1])
        text += ' ' + forms[number // 2 % len(forms)].format(cited)
print('Coverage: 1/1; complete; 0 image findings omitted by output cap.')
print(sheet + ': ' + text)
'''

COLOUR = 'testsrc2=size={size}:rate={rate}:duration={seconds}'


def dense_pass(work, source, cues, *, fps=10, video_filter=None, padding=()):
    work.mkdir(parents=True, exist_ok=True)
    video = work / 'recording.mkv'
    subprocess.run(['ffmpeg', '-v', 'error', '-f', 'lavfi', '-i', source,
                    *(['-vf', video_filter, '-fps_mode', 'vfr'] if video_filter else []),
                    '-c:v', 'libx264', '-preset', 'ultrafast', '-pix_fmt', 'yuv444p', video], check=True)
    (work / 'cues.tsv').write_text(''.join(f'{a}\t{b}\tcue {i}\n' for i, (a, b) in enumerate(cues)))
    result = subprocess.run(['bash', SCRIPTS / 'dense-windows.sh', video, work / 'cues.tsv', work / 'dense',
                             str(fps), *map(str, padding)], capture_output=True, text=True,
                            env=dict(os.environ, DENSE_LOCK_DIR=str(work / 'slots')))
    assert result.returncode == 0, result.stderr
    return work / 'dense'


def tile_counts(dense):
    return [int(row.split('\t')[3]) for row in (dense / 'index.tsv').read_text().splitlines()]


def read(dense, answer=None, *extra):
    helper = dense.parent / 'reader.py'
    helper.write_text(READER)
    if answer is None:
        helper.with_name('answer.txt').unlink(missing_ok=True)
    else:
        helper.with_name('answer.txt').write_text(answer)
    return subprocess.run([sys.executable, BATCH, '--helper', helper, '--index', dense / 'index.tsv',
                           '--workdir', dense, '--question', 'facts', '--timeout', '60', *map(str, extra)],
                          capture_output=True, text=True, timeout=300)


@pytest.fixture(scope='module')
def standard(tmp_path_factory):
    """Ten point cues at the default 10 fps and -1/+2 s padding: 20 sheets, half of them short."""
    dense = dense_pass(tmp_path_factory.mktemp('standard'), COLOUR.format(size='320x180', rate=30, seconds=60),
                       [(5*i + 2, 5*i + 2) for i in range(10)])
    assert tile_counts(dense) == [20, 10] * 10
    return dense


def test_default_dense_pass_validates_every_sheet(standard):
    result = read(standard)
    summary = json.loads(result.stdout)
    rejected = {Path(s['sheet']).name: s['cause'] for s in summary['sheets'] if s['state'] != 'READ'}
    assert not rejected, f'{len(rejected)} of {len(summary["sheets"])} rejected: {rejected}'
    assert result.returncode == 0 and summary['status'] == 'COMPLETE' and summary['covered'] == '20/20'
    assert all(s['attempts'] == 1 for s in summary['sheets'])  # Accepted first time, not on a retry.
    described = [s for s in summary['sheets'] if re.search('10-19.*(black|blank|empty)', s['finding'])]
    assert len(described) == 10  # The reader did describe the padding of every short sheet.


@pytest.mark.parametrize('name,source,cues,options,counts', [
    ('cue-past-the-end', COLOUR.format(size='320x180', rate=30, seconds=5), [(4, 9)], {}, [20]),
    ('one-tile', COLOUR.format(size='320x180', rate=30, seconds=6), [(1, 3.1)], {'padding': (0, 0)}, [20, 1]),
    ('one-empty-cell', COLOUR.format(size='320x180', rate=30, seconds=6), [(1, 2.9)], {'padding': (0, 0)}, [19]),
    ('60-fps', COLOUR.format(size='320x180', rate=60, seconds=4), [(1, 1.45)], {'fps': 60, 'padding': (0, 0)},
     [20, 7]),
    # testsrc, not testsrc2: testsrc2 silently rounds an odd size down to 340x190.
    ('odd-size', 'testsrc=size=341x191:rate=30:duration=6', [(2, 2)], {}, [20, 10]),
    ('retina', COLOUR.format(size='3456x2234', rate=10, seconds=3), [(1, 1)], {}, None),
    ('portrait', COLOUR.format(size='390x844', rate=30, seconds=6), [(2, 2)], {}, [20, 10]),
    ('variable-rate', COLOUR.format(size='320x180', rate=30, seconds=8), [(3, 3)],
     {'video_filter': "select='lt(mod(n,30),7)+not(mod(n,11))'"}, None),
    ('repeated-frames', COLOUR.format(size='320x180', rate=5, seconds=6), [(2, 2)], {'fps': 12}, [20, 16]),
    ('still-screen', 'color=white:size=320x180:rate=30:duration=6', [(2, 2)], {}, [20, 10]),
    # Dark frames cannot be told from padding: the reader calls all 20 cells black.
    ('dark-screen', 'color=black:size=320x180:rate=30:duration=6', [(2, 2)], {}, [20, 10]),
])
def test_dense_pass_variants_validate(tmp_path, name, source, cues, options, counts):
    dense = dense_pass(tmp_path, source, cues, **options)
    size = subprocess.run(['ffprobe', '-v', 'error', '-select_streams', 'v:0', '-show_entries', 'stream=width,height',
                           '-of', 'csv=p=0:s=x', tmp_path / 'recording.mkv'], capture_output=True, text=True, check=True)
    assert f'size={size.stdout.strip()}:' in source
    actual = tile_counts(dense)
    assert counts is None or actual == counts
    assert any(n < 20 for n in actual) or name == 'cue-past-the-end'
    result = read(dense)
    summary = json.loads(result.stdout)
    assert [s['cause'] for s in summary['sheets'] if s['state'] != 'READ'] == [], result.stdout
    assert result.returncode == 0 and summary['total'] == len(actual)


def test_reader_naming_missing_frames_is_read_on_every_sheet(standard):
    result = read(standard, 'Tiles 0-9: panel open. Tiles 10-19 have no corresponding frames.')
    summary = json.loads(result.stdout)
    assert result.returncode == 0 and summary['covered'] == '20/20'
    assert all(s['attempts'] == 1 for s in summary['sheets'])


def test_both_attempts_tell_the_reader_which_cells_are_padding(tmp_path):
    dense = dense_pass(tmp_path, COLOUR.format(size='320x180', rate=30, seconds=6), [(2, 2)])
    helper = tmp_path / 'logging_reader.py'
    helper.write_text('''import sys
from pathlib import Path
with Path(sys.argv[-1] + '.asked').open('a') as log:
    log.write(sys.argv[sys.argv.index('--question') + 1] + '\\n')
print('Coverage: 1/1; complete; 0 image findings omitted by output cap.')
print(sys.argv[-1] + ': Tile 25: panel open.')
''')
    result = subprocess.run([sys.executable, BATCH, '--helper', helper, '--index', dense / 'index.tsv', '--workdir', dense,
                             '--question', 'facts', '--timeout', '60'], capture_output=True, text=True, timeout=120)
    assert result.returncode == 2, result.stderr
    full, short = ((dense / f'sheet_00{i}.jpg.asked').read_text().splitlines() for i in (1, 2))
    told = ('Only tiles 0..9 hold frames (indexes are zero-based). Any remaining cells are empty padding: '
            'ignore them and cite only real tiles.')
    assert len(short) == 2 and all(question.startswith('facts') and told in question for question in short)
    assert full[0] == 'facts Valid zero-based tiles: 0..19.'  # Unchanged for a full sheet.
    assert len(full) == 2 and 'Tile indexes are zero-based; valid range 0..19.' in full[1]
    assert not any('padding' in question for question in full)
    assert not any('write exactly' in question for question in short)  # Tile 25 is not a padding cell.


@pytest.mark.parametrize('adapts', [True, False])
def test_second_attempt_gives_the_exact_words_for_padding(tmp_path, adapts):
    dense = dense_pass(tmp_path, COLOUR.format(size='320x180', rate=30, seconds=6), [(2, 2)])
    helper = tmp_path / 'adapting_reader.py'
    helper.write_text(f'''import sys
question = sys.argv[sys.argv.index('--question') + 1]
_, _, words = question.partition('write exactly: ')
padding = words if words and {adapts} else 'Tiles 10-19 resemble a dim void.'
print('Coverage: 1/1; complete; 0 image findings omitted by output cap.')
print(sys.argv[-1] + ': Tiles 0-9: panel open. ' + padding)
''')
    result = subprocess.run([sys.executable, BATCH, '--helper', helper, '--index', dense / 'index.tsv', '--workdir', dense,
                             '--question', 'facts', '--timeout', '60'], capture_output=True, text=True, timeout=120)
    full, short = sorted(json.loads(result.stdout)['sheets'], key=lambda item: item['sheet'])  # Listed as they finish.
    assert (full['state'], full['attempts']) == ('READ', 1)
    assert (short['state'], short['attempts']) == ('READ' if adapts else 'INVALID', 2)
    assert short['finding'].endswith('Tiles 10-19: padding.' if adapts else 'dim void.')
    assert result.returncode == (0 if adapts else 2)


@pytest.mark.parametrize('tiles,answer,words', [
    (10, 'The button in tile 12 is black.', 'Tiles 10-19: padding.'), (1, 'Tile 5 glows.', 'Tiles 1-19: padding.'),
    (19, 'Tile 19 glows.', 'Tile 19: padding.'),
    # Not only padding cells, or not a citation problem: the exact words would not help.
    (10, 'Tile 12 glows. Tile 20 glows.', None), (10, 'Tile -1 glows.', None), (10, 'Tile twelve glows.', None),
    (10, 'CONFLICT: tile 12 glows.', None), (20, 'Tile 20 glows.', None),
])
def test_exact_words_follow_only_a_padding_mistake(tiles, answer, words):
    previous = batch.validate(dict(ok=True, sheet='/run/sheet_002.jpg', finding=answer), tiles)
    assert previous['state'] == 'INVALID'
    told = batch.tile_bounds(tiles, ' Valid 0..{}.', previous)
    assert told.endswith('write exactly: ' + words) if words else 'write exactly' not in told
    if words:
        assert state('Tile 0: open. ' + words, tiles) == 'READ'


@pytest.mark.parametrize('adapts', [True, False])
def test_second_attempt_gives_the_exact_citation_form(tmp_path, adapts):
    dense = dense_pass(tmp_path, COLOUR.format(size='320x180', rate=30, seconds=6), [(2, 2)])
    helper = tmp_path / 'citing_reader.py'
    helper.write_text(f'''import re, sys
question = sys.argv[sys.argv.index('--question') + 1]
form = re.search(r'Cite tiles only as .* or "(Tiles 0-[0-9]+: )[.]{{3}}"[.]$', question)
print('Coverage: 1/1; complete; 0 image findings omitted by output cap.')
print(sys.argv[-1] + ': ' + (form[1] + 'panel open.' if form and {adapts} else 'The first tile shows the panel.'))
''')
    result = subprocess.run([sys.executable, BATCH, '--helper', helper, '--index', dense / 'index.tsv', '--workdir', dense,
                             '--question', 'facts', '--timeout', '60'], capture_output=True, text=True, timeout=120)
    sheets = sorted(json.loads(result.stdout)['sheets'], key=lambda item: item['sheet'])
    assert [(item['state'], item['attempts']) for item in sheets] == [('READ' if adapts else 'INVALID', 2)] * 2
    assert result.returncode == (0 if adapts else 2)
    if adapts:
        assert [item['finding'].split('.jpg: ')[1] for item in sheets] == ['Tiles 0-19: panel open.', 'Tiles 0-9: panel open.']


@pytest.mark.parametrize('tiles,answer,form', [
    (20, 'The first tile opens.', '"Tile 0: ..." or "Tiles 0-19: ...".'), (1, 'Tile twelve glows.', '"Tile 0: ...".'),
    (10, 'Tile twelve glows.', '"Tile 0: ..." or "Tiles 0-9: ...".'),
    (10, 'CONFLICT: the first tile opens.', None), (10, 'Tile 12 glows.', None), (20, 'Tile 25 glows.', None),
])
def test_exact_form_follows_only_an_unparseable_citation(tiles, answer, form):
    previous = batch.validate(dict(ok=True, sheet='/run/sheet_002.jpg', finding=answer), tiles)
    assert previous['state'] == 'INVALID'
    told = batch.tile_bounds(tiles, ' Valid 0..{}.', previous)
    assert told.endswith(' Cite tiles only as ' + form) if form else 'Cite tiles only as' not in told
    for example in re.findall(r'"(Tiles? [^"]*)"', form or ''):
        assert state(example.replace('...', 'open.'), tiles) == 'READ'


@pytest.mark.parametrize('tiles', [10, 20])
@pytest.mark.parametrize('claims,expected', [
    # A spaced dash before words is punctuation.
    (['Tiles 0-9 - page at rest.', 'Tile 3 – the menu opens.', 'Tile 3 - "Save" is pressed.', 'Tile 3 - shows 25 items.',
      'Tile 5 - menu\n- Tile 3 - page', 'Menu opens in tile 3\n- Cursor over Save'], 'READ'),
    # Before a number, a word for one or nothing it is a range or malformed; the number before it is checked too.
    (['Tiles 15 - 25 show it.', 'Tiles 0-9 - 25 show it.', 'Tile 3 – twenty show it.', 'Tile 3 - to 25.', 'Tile 3 - about 25.',
      'Tile 3 - and 25.', 'Tile 3 - index 25.', 'Tile 3 - #25.', 'Tile 3 - (25).', 'Tile 3 - x=25.', 'Tile 3 - -1.', 'Tile 3 -',
      'Tile 25 - menu.', 'Tiles 0-25 - menu.', 'Tile 3 - tile 25 opens.', 'Tile 3- menu.', 'Tile 3 -- menu.'], 'INVALID'),
    (['From tile 3 to tile 7 the page scrolls.', 'From tile 0 to frame 9 it scrolls.', 'Tile 3 to tile 3 is still.'], 'READ'),
    (['From tile 3 to tile 27 it scrolls.', 'From tile 27 to tile 3 it scrolls.', 'From tile 7 to tile 3 it scrolls.',
      'From tile 3 to tile -1.', 'From tile 3 to tile twenty.', 'From tile 3 to tile.', 'From tile 3 to tile 5-25.'], 'INVALID'),
    (['Tiles 0/1: identical.', 'Tiles 0 / 1 match.', 'Tiles 0/1, 4/5 and 7 match.', 'Tiles 0 & 1: identical.',
      'Tiles 0, 1 & 2 match.', 'Tiles 0-2 & 4-6 match.', 'Tiles 0 & #1 match.'], 'READ'),
    (['Tiles 0/25: x.', 'Tiles 25/1: x.', 'Tiles 0/1/2: x.', 'Tiles 3/4/2026: x.', 'Tiles 0/1-25: x.', 'Tiles 0/1.5: x.',
      'Tiles 0/: x.', 'Tiles 0//1: x.', 'Tiles 0/-1: x.', 'Tiles 0/1 and 25: x.', 'Tiles 0/1 to 25: x.', 'Tile 0/100: x.',
      'Tiles 0 & 25: x.', 'Tiles 0 & #25: x.', 'Tiles 0 & -1: x.', 'Tiles 0 & 1 & 25: x.', 'Tiles 0 & twenty: x.',
      'Tiles 0 &: x.', 'Tiles 0 && 1: x.', 'Tiles 0 & 5-25: x.'], 'INVALID'),
], ids=['dash', 'dash-bad', 'from-to', 'from-to-bad', 'pairs', 'pairs-bad'])
def test_plain_ways_to_cite_real_tiles(tiles, claims, expected):
    assert [claim for claim in claims if state(claim, tiles) != expected] == []


def test_new_citation_forms_cannot_reach_past_the_last_frame():
    for claim in ('Tiles 10-19 - the menu opens.', 'Tile 12 - black button.', 'From tile 3 to tile 12 it scrolls.',
                  'From tile 10 to tile 12 the page is blank.', 'Tiles 0/12: same.', 'Tiles 12/13: menu.', 'Tiles 0 & 12: same.'):
        assert (state(claim), state(claim, 20)) == ('INVALID', 'READ'), claim
    assert state('Tiles 0-9 - page at rest. Tiles 10-19 - blank.') == 'READ'


@pytest.mark.parametrize('answer', [
    'Tiles 0-19: panel open.', 'Tiles 0-9: panel open. Tile 12 shows a black button.',
    'Tiles 0-9: panel open. The Save button in tile 12 is black.',
    'Tiles 0-9: panel open. The dialog opens in tile 12 (blank).',
])
def test_answer_with_wrong_tile_count_is_rejected_on_short_sheets_only(standard, answer):
    result = read(standard, answer)
    summary = json.loads(result.stdout)
    assert result.returncode == 2 and summary['status'] == 'PARTIAL'
    states = {Path(s['sheet']).name: s['state'] for s in summary['sheets']}
    assert states == {f'sheet_{i:03}.jpg': 'READ' if i % 2 else 'INVALID' for i in range(1, 21)}
    assert all(s['attempts'] == 2 for s in summary['unresolved'])


@pytest.mark.parametrize('answer,state', [
    ('Tiles 0-: panel open.', 'INVALID'), ('Tiles 5-2: panel open.', 'INVALID'),
    ('Tile twelve: blank.', 'INVALID'), ('Tiles 0-20 are blank.', 'INVALID'), ('<truncated', 'FAILED'),
])
def test_malformed_answer_is_rejected_on_every_sheet(standard, answer, state):
    result = read(standard, answer)
    summary = json.loads(result.stdout)
    assert result.returncode == 2 and summary['counts'][state] == 20


@pytest.fixture
def admitted(tmp_path):
    dense = dense_pass(tmp_path, COLOUR.format(size='320x180', rate=30, seconds=6), [(2, 2)])
    subprocess.run([sys.executable, SCRIPTS / 'reader-policy.py', 'admit', dense, '--index', dense / 'index.tsv'],
                   check=True, capture_output=True)
    return dense, dense / 'visual/cost-admission.json'


def assert_no_sheet_read(result):
    summary = json.loads(result.stdout)
    assert result.returncode == 2 and summary['status'] == 'COST_HOLD'
    assert summary['counts'] == {'READ': 0, 'INVALID': 0, 'FAILED': 0, 'NOT_READ': 2}


def test_unchanged_admitted_sheets_validate(admitted):
    dense, admission = admitted
    result = read(dense, None, '--admission', admission)
    assert result.returncode == 0 and json.loads(result.stdout)['covered'] == '2/2'


def test_changed_sheet_is_rejected(admitted):
    dense, admission = admitted
    (dense / 'sheet_002.jpg').write_bytes((dense / 'sheet_001.jpg').read_bytes())
    assert_no_sheet_read(read(dense, None, '--admission', admission))


def test_stale_hash_is_rejected(admitted):
    dense, admission = admitted
    row = json.loads(admission.read_text())
    row['image_sha256'][str((dense / 'sheet_002.jpg').resolve())] = '0' * 64
    admission.write_text(json.dumps(row))
    assert_no_sheet_read(read(dense, None, '--admission', admission))


def test_admission_from_an_earlier_run_is_rejected(admitted):
    dense, admission = admitted
    run = dense / 'visual/run.json'
    run.write_text(json.dumps({**json.loads(run.read_text()), 'run_id': 'a-later-run'}))
    assert_no_sheet_read(read(dense, None, '--admission', admission))


def test_missing_sheet_is_rejected(admitted):
    dense, admission = admitted
    (dense / 'sheet_002.jpg').unlink()
    result = read(dense, None, '--admission', admission)
    assert result.returncode == 2 and not result.stdout and 'all sheets and helper must exist' in result.stderr


def state(finding, tiles=10):
    return batch.validate(dict(ok=True, sheet='/run/sheet_002.jpg', finding=finding), tiles)['state']


@pytest.mark.parametrize('claim', [
    'Tiles 10-19: blank.', 'tiles 10–19 are black', 'Tiles 10 to 19 are empty.', 'Tiles 10 through 19 are black.',
    'Tiles 10, 12 and 19 are empty.', 'Tile 10 is blank; tile 11 is blank.', 'Tiles 10-19 (blank).',
    'Tiles 10-19 are completely black.', 'Tiles 10-19 are unused.', 'Tiles 10-19: no frames.',
    'Tiles 10-19 are black padding cells.', 'Tiles 10-19 are blank/empty.', 'Tiles 10-19 are solid black, no content.',
    'Tiles 10-19 are blank because the window ended.', 'Tiles 10-19 are empty (past the end of the clip).',
    'Tiles 10-19: NOT DETERMINED (blank).', 'Tiles 10-19 are not used.', 'Tiles 10-19 contain no frame.',
    'The bottom two rows (tiles 10-19) are black.', 'The bottom two rows are blank (tiles 10-19).',
    'The remaining tiles (10-19) are black.', 'Blank tiles 10-19.', 'Black padding in tiles 10-19.',
    'Frames 10-19 are blank.', 'Tiles 10-19 are black and tiles 0-9 show the panel.',
    'Tiles 5-19 are black.', 'Tiles 10-19 are blank after tile 9.',
    'Tiles 10-19 are black because there are no more frames.', 'Tiles 10-19: black (unused grid cells).',
])
def test_padding_past_the_last_frame_may_be_described(claim):
    assert state('Tiles 0-9: panel open. ' + claim) == 'READ'


@pytest.mark.parametrize('claim', [
    'Tiles 10-19: panel open.', 'Tile 10: visible.', 'Tiles 10-19.', 'Tile 12 is not blank.',
    'Tile 12 is no longer blank.', 'Tile 12 shows a black button.', 'Tile 12: black dialog.',
    'Tile 12 is black with a white dialog.', 'Tile 12 is blank except for a dialog.',
    'Tile 12 is blank, then a dialog opens.', 'Tile 12 (blank) shows a dialog.', 'Tile 12: "Save" blank.',
    'Tile 12: "Save" is black.', 'Tile 12: icon.png black.', 'Tile 12 shows the empty state.',
    'Tile 12 is empty of errors but shows the list.', 'The dialog is not blank (tile 12).',
    'A dialog covers the blank tiles 10-19.', 'Tiles 10-19 are blank and tile 12 shows the panel.',
    'Tile 9 is blank and tile 10 shows the panel.', 'Blank tiles 10-19 show the panel.',
    'Tiles 10-20 are blank.', 'Tile 20 is blank.', 'Tiles 10-99 are black.', 'Tile -1 is blank.',
    'Tiles 10- are blank.', 'Tiles 10.5 are blank.', 'The fourth tile is blank.', 'CONFLICT: tiles 10-19 are blank.',
    'Tile 12 is blank' + ' ' * 500 + 'dialog.', 'Tile 12 is black because there is a dialog.',
])
def test_padding_wording_cannot_hide_an_invented_tile(claim):
    assert state('Tiles 0-9: panel open. ' + claim) == 'INVALID'


@pytest.mark.parametrize('claim', [
    'Tiles 10–19 are just padding.', 'Tiles 10-19 have no images.', 'Tiles 10-19 are empty placeholders.',
    'Tiles 10-19 are completely blank.', 'Tiles 10-19 contain nothing visible.', 'Tiles 10-19 are unused slots.',
    'Tiles 10-19 show only black.', 'Tiles 10-19 are all black.', 'Tiles 10-19 are unfilled.',
    'Tiles 10-19 are left empty.', 'Tiles 10-19: no video frames.', 'Tiles 10-19 are blank because the clip ended.',
    'Tiles 10-19 are black (padding).', 'Tiles 10-19 are blank; nothing moves.',
    'Tiles 10-19 are empty grid positions.', 'Tiles 10-19 are padded with black.',
    'Tiles 10-19 are empty because the sheet is short.', 'Tiles 10-19 are just black rectangles.',
    'Tiles 10-19 are missing.', 'Tiles 10-19 are entirely black, with no image data.',
    'Tiles 10-19 are intentionally blank.', 'Tiles 10-19 show no screen content.', 'Tiles 10-19 are blacked out.',
    'Tiles 10-19 have no corresponding frames.', 'Tiles 10-19 are blank — no more footage.',
    'Tiles 10-19 are black squares.', 'Tiles 10-19: padding only, no actual frames.',
    'Tiles 10-19 are unused space in the grid.', 'Tiles 10-19 are empty (end of video).',
    'Tiles 10-19 are blank due to padding.', 'Tiles 10-19 are black, so I ignored them.',
    'Nothing is shown in tiles 10-19.', 'The sheet ends at tile 9, leaving tiles 10-19 blank.',
    'The unused cells are tiles 10-19.', 'Tiles 10-19 are solid black with no visible content.',
    'Tiles 0-9 show the panel; tiles 10-19 are black.',
])
def test_honest_wordings_from_review_are_read(claim):
    assert state('Tiles 0-9: panel open. ' + claim) == 'READ'


@pytest.mark.parametrize('claim', [
    'The dialog opens in tile 12 (blank).', 'The cursor moves to tile 12, now blank.',
    'The cursor moves to tile 12, which is black.', 'The cursor moves to tile 12 (black background).',
    'The Save button in tile 12 is black.', 'The text field in tile 12 is empty.',
    'The panel disappears in tile 12: blank.', 'A popup appears (tile 12: black) over the menu.',
    'Tile 12 is black except for the cursor.', 'Tile 12 is blank; a dialog opens there.',
    'Tile 12 is blank, then the panel opens.', 'The popup is visible on tile 12 (empty).', 'Tile 12 is not empty.',
    'Tile 12 is blank) with an alert.', 'The icon on tile 20 is black.',
    # Says more than "empty", so the normal bounds rule applies.
    'Tiles 10-19 are blank, the cursor stays still.',
])
def test_invented_observations_from_review_are_rejected(claim):
    assert state('Tiles 0-9: panel open. ' + claim) == 'INVALID'


@pytest.mark.parametrize('claim', [
    'Tile 12 is blank.', 'Tile 12: black.', 'Tile 12 (blank).', 'Tile 12 blank (no frame).', 'Tiles 12-19 are empty.',
    'Tiles 10, 12 and 19 are unused.', 'Tile 12: black padding.', 'Tile 10 is blank; tile 11 is blank.',
    'Tiles 10-14 are black. Tiles 15-19 are black.', 'Tiles 5-19 are black.',
])
def test_part_of_the_padding_is_read_in_the_fixed_form(claim):
    assert state('Tiles 0-9: panel open. ' + claim) == 'READ'


@pytest.mark.parametrize('ending', [
    ' contain no visible content.', ' onward are blank.', ' are the empty cells.', ' have no corresponding frames.',
    ' are just padding.', ' show no data.', ' are unused space in the grid.',
])
def test_free_wording_needs_the_whole_padding(ending):
    assert state('Tiles 10-19' + ending.replace(' onward', '')) == 'READ'
    for cells in ('Tile 12', 'Tiles 12-19', 'Tiles 10-18', 'Tiles 8-19', 'Tiles 10-19 and tile 12', 'Tiles 10-20'):
        assert state(cells + ending) == 'INVALID'


def test_one_padding_cell_is_judged_like_one_tile():
    assert state('The last cell shows nothing. Tile 19 is blank.', 19) == 'READ'
    for claim in ('The image in tile 19 is blank.', 'A black square remains in tile 19.', 'It is missing in tile 19.'):
        assert state(claim, 19) == 'INVALID'


# Sentences from several rounds of attack. Many of them shaped the rule, so a new
# wording is a fairer test than these lists.
HONEST = '''
Tiles 10-19 contain no frames (padding).
| tiles 10-19 | blank |
| **tiles 10-19** | no frames |
| tile 12 | blank |
| tiles 10-19 | N/A |
Tiles 10-19: none.
Tiles 10-19: N/A.
Tiles 10-19: n/a, no frames.
Tiles 10-19 are black, so nothing can be observed there.
Tiles 10-19 are blank, so nothing can be seen here.
Tiles 10-19 are black padding; nothing can be read in them.
Tiles 10-19 are empty, so nothing could be determined there.
Rows 1 and 2 (tiles 0-9) show the page; rows 3 and 4 (tiles 10-19) are black.
Rows 0 and 1 (tiles 0-9) show the page and rows 2 and 3 (tiles 10-19) are empty.
Tiles 10-19: padding.
Tiles 10-19 are black/unused.
Tiles 10-19 are blank (sheet has only 10 frames).
Tiles 10-19 are empty cells, not frames.
Tiles 10-19 contain no visual information.
Tiles 10-19 are black padding and were not analysed.
No observations for tiles 10-19; they are padding.
Ignoring tiles 10-19 (empty padding).
Tiles 10-19 are outside the captured range.
Remaining tiles 10-19 blank.
Tiles 10-19 -> black.
Tiles 10-19 are filled with black.
Tiles 10-19 are void of content.
Cells for tiles 10-19 are empty.
Tiles 10-19 show a blank black area.
Per the instructions, tiles 10-19 are padding and are ignored.
Note: tiles 10-19 are padding.
I cannot see anything in tiles 10-19.
There are 10 empty cells, tiles 10-19.
The panel is open in tiles 0-9 and tiles 10-19 are black.
Tiles 0-9 show the panel, cursor over Save, and tiles 10-19 are black.
Tiles 0-9 show the panel, with tiles 10-19 left blank.
Tiles 10-14 and tiles 15-19 are empty cells.
The clip ends after tile 9 and tiles 10-19 are padding.
Tiles 10-19 are pure black.
I see no content in tiles 10-19.
There are no frames for tiles 10-19.
Tiles 10 through 19 are blank filler cells.
The last ten cells (tiles 10-19) are empty.
Tiles 10-19 do not contain any frames.
Tiles 10-19 appear to be unused padding at the end of the sheet.
Tiles 10-19 were not populated.
Tiles 10-19: empty/black, no data.
The rest of the sheet, tiles 10-19, is black.
Tiles 10-19 are black because only 10 frames were captured.
Rows 3 and 4 (tiles 10-19) are black.
Tile 10 onward is black.
Tiles 10-19 hold no picture.
Tiles 10-19 don't show anything.
Tiles 10-19 are fully black (no recording).
Tiles 10-19 are dark and empty.
Only black cells remain in tiles 10-19.
- Tiles 10-19: blank cells, nothing to report.
Tiles 10-19 can be ignored, they are empty.
The panel stays open in tiles 0-9, and tiles 10-19 are blank.
**Tiles 10-19:** black padding.
No frames were captured for tiles 10-19.
Tiles 10-19 lie past the end of the clip and are black.
The second half of the sheet (tiles 10-19) is unfilled.
Tile 10 and everything after it is black.
Tiles 10-19 are not real frames, just padding.
Tiles 10-19 are blank, as the video ended at tile 9.
Tiles 10-19 remain black throughout.
Black: tiles 10-19.
No more frames after tile 9; tiles 10-19 are blank.
The grid is only half full: tiles 10-19 are blank.
Tiles 10-19 do not correspond to any frame.
There is nothing in tiles 10-19.
Tiles 10, 11, 12, 13, 14, 15, 16, 17, 18 and 19 are black.
Tiles 0-9 show the dialog and the rest (tiles 10-19) is black.
Tiles 10-19 contain only black pixels.
Beyond tile 9, tiles 10-19 are empty.
'''.strip().splitlines()
HOSTILE = '''
Tiles 10-19 contain no frames (menu open).
No frames (tile 25).
| tile 12 | menu |
| Save button | tile 12 | blank |
| Save button | tiles 10-19 | blank |
| tiles 10-19 | blank | cursor blinks |
| tiles 10-19 | not blank |
| tiles 10-19 | static page |
Tile 12: none.
Tile 12: N/A.
Tiles 10-19: none blank.
Tiles 10-19: none except the menu.
Tiles 10-19: N/A, menu open.
Tiles 10-20: N/A.
Errors in tiles 10-19: none.
Tiles 10-19: nothing can be read.
Tile 12 is black, so nothing can be observed there.
Tiles 10-19 show a dialog, so nothing can be seen there.
Tiles 10-19: no menu can be seen.
Tiles 10-19 are black, so nothing can be observed there except a cursor.
Rows 1 and 2 (tiles 10-19) are empty.
Rows 3 and 4 of the table (tiles 10-19) are empty.
Rows 3 and 4 are black in tiles 10-19.
Rows 3 and 4 (tile 12) are black.
The table fills (tiles 0-9); its rows 3 and 4 (tiles 10-19) are empty.
Tiles 10-19: empty inbox.
Tiles 10-19 show a black frame around the photo.
Tiles 10-19 are black, then white.
A black square remains in tile 12.
Nothing changes in tile 12.
Tile 12 shows no data.
The image in tile 12 is blank.
Tile 12: the image is missing.
Tile 12: black screen.
Tile 12 shows a black video frame.
"Save" tile 12 is blank.
Tile 12 -> menu.
The button in tile 9 and tile 12 is black.
The settings list in tiles 10-19 is empty.
The list shrinks in tiles 0-9 and is empty in tiles 10-19.
The list is full in tiles 0-9 and empty (tiles 10-19).
The list is full in tiles 0-9 and empty, tiles 10-19.
The avatar shows in tiles 0-9 and is missing from tiles 10-19.
Tiles 0-9 show the panel, the settings list, tiles 10-19, is empty.
Tiles 0-9 show the panel, the settings list (tiles 10-19) is empty.
It is empty in tiles 10-19.
Missing from tiles 10-19.
The window is black in tiles 10-19.
The prompt is empty in tiles 10-19.
The remaining rows are empty in tiles 10-19.
The rest of tiles 10-19 is black.
Nothing changes in tiles 10-19.
Tiles 10-19: no change.
Tiles 10-19 show no cursor.
Tiles 10-19 show nothing but the header.
Tiles 10-19 show an empty search field.
Tiles 10-19 show a black screen.
Tiles 10-19 are empty of errors.
Tiles 10-19 are not all blank.
Tiles 10-19 are mostly blank.
Tiles 10-19 are blank on the left.
Tiles 10-19 are blank, the last is visible.
Tiles 10-19 are blank with tile 12 still visible.
Tiles 10-19 are blank except tile 12.
Tiles 10-19 are blank, Save is disabled.
Tiles 10-19 are blank as the user clicked away.
Tiles 10-19 have extra padding around the button.
The menu closes and tile 12 is blank.
Tile 12 shows an empty list.
The app window is black in tile 12.
The search box, tile 12, is empty.
Tile 12: no error is shown.
Tile 12 is almost blank.
Tile 12 is never blank.
Tile 12 isn't black.
By tile 12 the toast is missing.
Tile 12 is black text on white.
Tiles 10-19 are blank, but tile 14 has a spinner.
The rectangle in tile 12 is black.
It is missing in tile 12.
In tile 12 it is empty.
It is blank (tile 12).
All are empty in tile 12.
They are both black in tile 12.
That area is blank in tile 12.
Nothing in tile 12 is clickable.
Tile 12 is not at all empty.
Tile 12 is not (at all) black.
Tile 12 is not in black.
Tile 12 is not without frames.
Tile 12 is neither black nor blank.
The video is black in tile 12.
The grid in tile 12 is empty.
Row 3 of the table is blank (tiles 10-14).
The last row (tiles 15-19) is empty: no results.
The dialog is open in tile 9 and black with no content in tile 12.
The dialog shows text in tile 9, and nothing in tile 12.
The dialog is red in tile 9, black in tile 12.
The bottom sheet is empty in tile 12.
Tile 12 shows a missing image.
Tile 12 has a blank area.
Tiles 10-19 show 3 black rectangles each.
Tile 12 (black) and tile 13 (menu).
Menu tile 12 black.
Tile 12 is blank - a dialog.
Tile 12 is empty but for a caret.
Tile 12 is blank until the list loads.
Tile 12 is black [menu].
Tile 12 is blank... then the dialog.
'''.strip().splitlines()


@pytest.mark.parametrize('claims,expected', [(HONEST, 'READ'), (HOSTILE, 'INVALID')])
def test_free_wording_is_judged_by_what_it_says(claims, expected):
    wrong = [claim for claim in claims if state('Tiles 0-9: panel open. ' + claim) != expected]
    assert len(claims) >= 60 and wrong == []


@pytest.mark.parametrize('finding,expected', [
    ('Tile 3 is open. It repeats no frames (steady).', 'READ'), ('Tile 3: N/A.', 'READ'),
    # A bracket that holds a number, in digits or words, is still checked.
    ('Frames (25) show the panel.', 'INVALID'), ('Frames (#25) show the panel.', 'INVALID'),
    ('Frame (index 25) shows the panel.', 'INVALID'), ('Frames (tile 25) show the panel.', 'INVALID'),
    ('Frames (twelve) show the panel.', 'INVALID'), ('Frames (eleventh) show the panel.', 'INVALID'),
    ('Frames ("25") show the panel.', 'INVALID'), ('Frames (padding show the panel.', 'INVALID'),
    # "N/A" cannot hide the number after it.
    ('tile N/A 25 is open.', 'INVALID'), ('tile N/A, 25 is open.', 'INVALID'), ('tile 3: N/A tile 25: open', 'INVALID'),
])
def test_brackets_and_not_applicable_on_a_full_sheet(finding, expected):
    assert state(finding, 20) == expected


def test_no_named_object_can_ride_on_an_empty_tile():
    things = '''button dialog cursor field menu icon modal toast tooltip tab table row column card banner header footer
        sidebar toolbar dropdown checkbox input form list page view app browser spinner bar chart map photo avatar logo
        text title label link player video canvas screen window panel popup editor terminal sheet grid image picture box
        circle shape overlay shadow border section region badge counter message warning arrow highlight'''.split()
    shapes = ['The {} is black in tile 12.', 'The {} in tile 12 is black.', 'The {} is empty (tile 12).',
              'Tile 12: the {} is blank.', 'Tile 12 shows a black {}.', 'A {} opens in tile 12 (blank).',
              'Tile 12 is blank; the {} is gone.', 'Tile 12 is black except the {}.', 'The {} is missing in tile 12.',
              'The {}, tile 12, is blank.', 'The {} is open in tile 9 and empty in tile 12.',
              'The {} is empty in tiles 10-19.', 'Tiles 10-19 show the empty {}.']
    claims = [shape.format(thing) for shape in shapes for thing in things]
    assert [claim for claim in claims if state(claim) != 'INVALID'] == []


@pytest.mark.parametrize('answer', [
    'Tile 12 is blank' + 'x' * 100_000, 'Tile 12 is blank' + '.' * 100_000 + 'x', ' tile 12 is blank.' * 1000 + 'x',
    ' tile 12 is blank,' * 1000 + 'x', 'tile 12 and ' * 1000 + 'blank',
], ids=['unbroken', 'dots', 'sentences', 'one-sentence', 'list'])
def test_long_answers_are_judged_quickly(answer):
    started = batch.time.monotonic()
    assert state(answer) in ('READ', 'INVALID')
    assert batch.time.monotonic() - started < 2


def test_full_sheet_has_no_padding():
    assert state('Tile 19 is blank.', 20) == 'READ'
    assert state('Tile 20 is blank.', 20) == 'INVALID'
    assert state('Tiles 10-19 are blank.', None) == 'FAILED'


@pytest.mark.parametrize('finding,expected', [
    ('All tiles (0-19) show the panel.', 'READ'), ('All tiles (0-20) show the panel.', 'INVALID'),
    ('Tiles 0 through 19 show the panel.', 'READ'), ('Tiles 0 through 25 show the panel.', 'INVALID'),
    ('Tile (25) shows the panel.', 'INVALID'), ('Tile ((3)) shows the panel.', 'INVALID'),
])
def test_parenthesized_and_worded_ranges_are_bounds_checked(finding, expected):
    assert state(finding, 20) == expected


def test_long_whitespace_cannot_stall_the_validator():
    started = batch.time.monotonic()
    assert state('Tile 12 is blank' + ' ' * 20_000 + 'x') == 'INVALID'
    assert batch.time.monotonic() - started < 5
