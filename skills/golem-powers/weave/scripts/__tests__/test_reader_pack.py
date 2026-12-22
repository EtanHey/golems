"""Synthetic contract tests, including the real command line."""
import importlib.util
import json
import re
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

SCRIPT = Path(__file__).resolve().parents[1] / 'reader_pack.py'
spec = importlib.util.spec_from_file_location('reader_pack', SCRIPT)
rp = importlib.util.module_from_spec(spec)
spec.loader.exec_module(rp)


class ReaderPackTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.chunk = self.root / 'chunk'
        self.out = self.root / 'pack'
        self.data = [('sheet-a', i, dict(kind='owner', tool=None, ts='2020-01-01T12:34:56Z',
                     text=f'synthetic evidence number {i}', raw_path='synthetic.jsonl',
                     raw_line=i + 10, unit_id='synthetic-unit', truncated=False)) for i in range(1, 8)]
        self.write()

    def write(self):
        self.chunk.write_text('\n'.join(f'{p}:{n}|{json.dumps(r)}' for p, n, r in self.data))

    def finding(self, span=None, quote='synthetic evidence number 1'):
        return dict(question_id='Q1', claim='Synthetic claim', quote=quote,
                    rows=span or [1, 1], confidence='high')

    def check_rejected(self, reason, finding=None):
        with self.assertRaisesRegex(rp.Invalid, reason):
            rp.expand_one(finding or self.finding([1, 2]), rp.rows(self.chunk), rp.mapping(rp.rows(self.chunk)))

    def test_lossless_roundtrip_and_mode(self):
        self.data[0][2].update(text='first\nsecond\n', tool='synthetic', truncated=True, ts='2020-01-01T12:34:56.123Z')
        self.data[1][2].update(ts='2020-01-02T02:03:04+00:00')
        self.data[2][2].update(unit_id='second-unit', raw_path='other.jsonl')
        self.data[3][2].update(ts=None, text='')
        self.write()
        self.assertEqual(rp.pack(self.chunk, self.out, True), dict(transport_rows=0, duplicate_lines=0, omitted_rows=0))
        body = (self.out / 'body.txt').read_text().split('\n\n', 1)[1]
        pattern = re.compile(r'^⟦(\d+)⟧ (S\d+)(?: (\d{4}-\d\d-\d\d))?(?: (\d\d:\d\d:\d\d))? ([a-z_]+)(?: ‹([^›]*)›)?( cut)?\n', re.M)
        matches = list(pattern.finditer(body))
        self.assertEqual(len(matches), len(self.data))
        days = {}
        saved = json.loads((self.out / 'row-map.json').read_text())['rows']
        for i, match in enumerate(matches):
            number, session, day, time, kind, tool, cut = match.groups()
            if day:
                days[session] = day
            end = matches[i+1].start() if i+1 < len(matches) else len(body)
            restored = dict(kind=kind, tool=tool, truncated=bool(cut),
                text=body[match.end():end-1], ts=f'{days[session]}T{time}' if time else None)
            row = self.data[i][2]
            self.assertEqual(restored, {k: (v[:19] if k == 'ts' and v else v) for k, v in row.items() if k in restored})
            self.assertEqual(saved[number]['ts'], row['ts'])
        for name in ('body.txt', 'row-map.json'):
            self.assertEqual((self.out / name).stat().st_mode & 0o777, 0o600)
        with self.assertRaises(FileExistsError):
            rp.pack(self.chunk, self.out)

    def test_each_transport_cut_and_lossless(self):
        for tool in rp.TRANSPORT:
            for kind in ('tool_call', 'tool_result'):
                self.data[0][2].update(tool=tool, kind=kind)
                self.write()
                target = self.root / f'out-{len(list(self.root.iterdir()))}'
                self.assertEqual(rp.pack(self.chunk, target)['transport_rows'], 1)
                self.assertNotIn(self.data[0][2]['text'], (target / 'body.txt').read_text())
        self.assertEqual(rp.pack(self.chunk, self.out, True)['transport_rows'], 0)

    def test_dedup_threshold_and_closed_list(self):
        self.data[0][2].update(text='x'*20 + '\nshort\n' + 'y'*19, tool='unknown', kind='tool_call')
        self.data[1][2]['text'] = '  ' + 'x'*20 + '  \nshort\n' + 'y'*19
        self.write()
        self.assertEqual(rp.pack(self.chunk, self.out)['duplicate_lines'], 1)
        body = (self.out / 'body.txt').read_text()
        self.assertEqual(body.count('short'), 2)
        self.assertEqual(body.count('y'*19), 2)

    def test_unicode_line_separator_and_header_injection(self):
        self.data[0][2]['text'] = 'synthetic\u2028evidence\u0085text'
        self.write()
        self.chunk.write_text(self.chunk.read_text().replace('\\u2028', '\u2028').replace('\\u0085', '\u0085'))
        self.assertEqual(rp.rows(self.chunk)[0][2]['text'], self.data[0][2]['text'])
        for key in ('kind', 'tool'):
            for bad in ('owner\nspoof', 'owner›spoof', 'owner\rspoof'):
                self.data[0][2][key] = bad
                self.write()
                with self.assertRaises(rp.Invalid):
                    rp.rows(self.chunk)
            self.data[0][2][key] = 'owner' if key == 'kind' else None

    def test_empty_rows_omitted_except_date_header(self):
        for _, _, row in self.data:
            row.update(text='', kind='tool_result', tool='wait')
        self.write()
        counts = rp.pack(self.chunk, self.out)
        self.assertEqual(counts['omitted_rows'], 6)
        self.assertIn('⟦1⟧', (self.out / 'body.txt').read_text())
        self.assertNotIn('⟦2⟧', (self.out / 'body.txt').read_text())

    def test_expand_valid_and_normalized_quote(self):
        self.data[0][2]['text'] = 'synthetic\n evidence  number 1'
        self.write()
        rp.pack(self.chunk, self.out)
        findings = self.root / 'findings'
        findings.write_text(json.dumps(self.finding([1, 2])))
        accepted, rejected = rp.expand(findings, self.out / 'row-map.json', self.chunk)
        self.assertEqual(rejected, {})
        self.assertEqual(accepted[0], dict(question_id='Q1', claim='Synthetic claim', quote='synthetic evidence number 1',
            confidence='high', source_path='sheet-a', line_start=1, line_end=2,
            raw_path='synthetic.jsonl', raw_line=11, unit_id='synthetic-unit'))

    def test_range_rejections(self):
        for span, reason in [([1, 6], 'invalid_range'), ([2, 1], 'invalid_range'),
                             ([0, 1], 'unknown_row'), ([8, 8], 'unknown_row'),
                             ([True, 1], 'invalid_range'), ([1], 'invalid_range')]:
            with self.subTest(span=span):
                self.check_rejected(reason, self.finding(span))

    def test_sheet_gap(self):
        p, _, r = self.data[1]
        self.data[1] = p, 3, r
        self.write()
        self.check_rejected('sheet_gap')

    def test_cross_session_and_sheet(self):
        for key in ('unit_id', 'raw_path', 'sheet'):
            with self.subTest(key=key):
                p, n, r = self.data[1]
                old = r.copy()
                if key == 'sheet':
                    self.data[1] = 'sheet-b', n, r
                else:
                    r[key] = 'other'
                self.write()
                self.check_rejected('cross_session_or_sheet')
                self.data[1] = p, n, old

    def test_quote_rejections(self):
        for quote in ('invented quote', '', 'synthetic evidence number 7', 'number 1 synthetic evidence'):
            self.check_rejected('quote_mismatch', self.finding(quote=quote))

    def test_malformed_unknown_and_marker_fail_closed(self):
        base = self.chunk.read_text()
        for text in ('bad private text', base.replace('"kind":', '"unknown":', 1),
                     base.replace('synthetic evidence number 1', 'hello\\n⟦999⟧ injected', 1),
                     base.replace('"raw_line": 11', '"raw_line": true', 1),
                     base.replace('"kind": "owner"', '"kind": "owner", "kind": "owner"', 1)):
            self.chunk.write_text(text)
            result = subprocess.run([sys.executable, str(SCRIPT), 'pack', str(self.chunk), str(self.out)], capture_output=True, text=True)
            self.assertEqual(result.returncode, 2)
            self.assertNotIn('private text', result.stderr)
            self.assertNotIn('injected', result.stderr)
            self.assertFalse(self.out.exists())
        self.chunk.write_text(base)

    def test_map_tampering_and_wrong_chunk(self):
        rp.pack(self.chunk, self.out)
        findings = self.root / 'findings'
        findings.write_text(json.dumps(self.finding()))
        saved = self.out / 'row-map.json'
        data = json.loads(saved.read_text())
        data['rows']['1']['line'] = 99
        saved.write_text(json.dumps(data))
        with self.assertRaisesRegex(rp.Invalid, 'map_mismatch'):
            rp.expand(findings, saved, self.chunk)

    def test_cli_counts_rejections_and_unknown_keys(self):
        rp.pack(self.chunk, self.out)
        findings = self.root / 'findings'
        unknown = dict(self.finding(), unknown='value')
        findings.write_text('\n'.join(map(json.dumps, [self.finding(), self.finding(quote='absent'), unknown])) + '\nmalformed')
        result = subprocess.run([sys.executable, str(SCRIPT), 'expand', str(findings), str(self.out / 'row-map.json'), str(self.chunk)], capture_output=True, text=True)
        self.assertEqual(result.returncode, 1)
        self.assertEqual(len(result.stdout.splitlines()), 1)
        self.assertEqual(json.loads(result.stderr)['rejected'], dict(quote_mismatch=1, finding_keys=1, malformed_json=1))


if __name__ == '__main__':
    unittest.main()
