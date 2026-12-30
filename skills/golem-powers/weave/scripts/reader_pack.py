"""Compact weave reader inputs; all diagnostics deliberately omit input text."""
import argparse
import collections
from datetime import date
import hashlib
import json
import os
from pathlib import Path
import re
import sys

BREAKS = re.compile(r'\r\n|[\r\v\f\x1c-\x1e\x85\u2028\u2029]')

def display(text):
    return BREAKS.sub('\n', text).replace('⟦', '[[').replace('⟧', ']]')

def unsafe(value):
    return any(c in '⟦⟧' or ord(c) < 32 or 127 <= ord(c) <= 159 or c in '\u2028\u2029' for c in value)

KEYS = {'kind', 'tool', 'ts', 'text', 'raw_path', 'raw_line', 'unit_id', 'truncated'}
TRANSPORT = {'wait', 'sleep', 'Monitor', 'mcp__t3-code__t3_attachment_prepare_upload',
             'mcp__t3-code__t3_thread_send_attachments', 'mcp__t3-code__t3_background_wait'}


class Invalid(ValueError):
    pass


def decode(value):
    def unique(pairs):
        result = {}
        for key, val in pairs:
            if key in result:
                raise Invalid('duplicate_key')
            result[key] = val
        return result
    try:
        return json.loads(value, object_pairs_hook=unique)
    except (ValueError, TypeError, RecursionError):
        raise Invalid('malformed_json') from None


def rows(path):
    result = []
    locations = set()
    for value in Path(path).read_text().split('\n'):
        if not value:
            continue
        try:
            loc, raw = value.split('|', 1)
            sheet, line = loc.rsplit(':', 1)
            row = decode(raw)
            if not isinstance(row, dict) or set(row) != KEYS:
                raise Invalid('row_keys')
            if not sheet or unsafe(sheet) or int(line) < 1:
                raise Invalid('row_location')
            if (sheet, int(line)) in locations:
                raise Invalid('duplicate_location')
            locations.add((sheet, int(line)))
            for key in ('kind', 'text', 'raw_path', 'unit_id'):
                if not isinstance(row[key], str):
                    raise Invalid('row_type')
            if not row['kind'] or not row['raw_path'] or not row['unit_id']:
                raise Invalid('row_type')
            for key in ('tool', 'ts'):
                if row[key] is not None and not isinstance(row[key], str):
                    raise Invalid('row_type')
            if type(row['raw_line']) is not int or row['raw_line'] < 1 or type(row['truncated']) is not bool:
                raise Invalid('row_type')
            if any(unsafe(row[k] or '') for k in ('tool', 'raw_path', 'unit_id')) or '›' in (row['tool'] or ''):
                raise Invalid('header_injection')
            if not re.fullmatch(r'[a-z_]+', row['kind']):
                raise Invalid('invalid_kind')
            if row['ts'] and not re.match(r'^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d', row['ts']):
                raise Invalid('invalid_timestamp')
            if row['ts']:
                date.fromisoformat(row['ts'][:10])
            result.append((sheet, int(line), row))
        except (ValueError, TypeError, KeyError):
            raise Invalid('invalid_row') from None
    return result


def mapping(source):
    return {str(i): dict(source_path=p, line=n, raw_path=r['raw_path'],
                         raw_line=r['raw_line'], unit_id=r['unit_id'], ts=r['ts'])
            for i, (p, n, r) in enumerate(source, 1)}


def pack(chunk, out, lossless=False):
    source = rows(chunk)  # validate everything before publishing any output
    sessions, seen, body, days = {}, set(), [], {}
    cuts = collections.Counter(transport_rows=0, duplicate_lines=0, omitted_rows=0, changed_characters=0)
    for i, (sheet, line, row) in enumerate(source, 1):
        identity = (sheet, row['raw_path'], row['unit_id'])
        session = sessions.setdefault(identity, f'S{len(sessions) + 1}')
        text = row['text']
        changed = sum(1 for c in text if c in '⟦⟧' or BREAKS.fullmatch(c))
        if lossless and changed:
            raise Invalid('lossless_text_change')
        cuts['changed_characters'] += changed
        text = display(text)
        if not lossless:
            if row['kind'] in ('tool_call', 'tool_result') and row['tool'] in TRANSPORT:
                if text:
                    cuts['transport_rows'] += 1
                text = ''
            else:
                kept = []
                for part in text.split('\n'):
                    stripped = part.strip()
                    if len(stripped) >= 20 and stripped in seen:
                        cuts['duplicate_lines'] += 1
                    else:
                        kept.append(part)
                        seen.add(stripped)
                text = '\n'.join(kept)
        ts = row['ts'] or ''
        day, time = (ts[:10], ts[11:19]) if ts else ('', '')
        date_changed = bool(day and days.get(session) != day)
        header = f'⟦{i}⟧ {session}'
        if date_changed:
            header += f' {day}'
        if time:
            header += f' {time}'
        header += f" {row['kind']}"
        if row['tool']:
            header += f" ‹{row['tool']}›"
        if row['truncated']:
            header += ' cut'
        if day:
            days[session] = day
        if lossless or text.strip() or date_changed:
            body.append(header + '\n' + text)
        else:
            cuts['omitted_rows'] += 1
    counts = collections.Counter((k[0], k[1]) for k in sessions)
    header = '⟦sessions⟧ Sessions in this chunk:\n' + '\n'.join(
        f'{v} = {k[0]} | {k[1]}' + (f' | {k[2]}' if counts[k[:2]] > 1 else '')
        for k, v in sessions.items())
    output = Path(out)
    output.mkdir(mode=0o700, parents=False, exist_ok=False)
    artifacts = {'body.txt': header + '\n\n' + '\n'.join(body) + '\n',
                 'row-map.json': json.dumps({'sha256': hashlib.sha256(Path(chunk).read_bytes()).hexdigest(), 'rows': mapping(source)}) + '\n'}
    for name, value in artifacts.items():
        fd = os.open(output / name, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, 'w') as stream:
            stream.write(value)
    return dict(cuts)


def normal(text):
    return ' '.join(text.split())


def expand_one(finding, source, rmap):
    required = {'question_id', 'claim', 'quote', 'rows', 'confidence'}
    if not isinstance(finding, dict) or set(finding) != required:
        raise Invalid('finding_keys')
    span = finding['rows']
    if not isinstance(span, list) or len(span) != 2 or any(type(n) is not int for n in span):
        raise Invalid('invalid_range')
    a, b = span
    if not 0 <= b - a <= 4:
        raise Invalid('invalid_range')
    if any(str(i) not in rmap for i in range(a, b + 1)):
        raise Invalid('unknown_row')
    selected = [rmap[str(i)] for i in range(a, b + 1)]
    x = selected[0]
    for offset, row in enumerate(selected):
        if any(row[k] != x[k] for k in ('source_path', 'raw_path', 'unit_id')):
            raise Invalid('cross_session_or_sheet')
        if row['line'] != x['line'] + offset:
            raise Invalid('sheet_gap')
    if any(not isinstance(finding[k], str) for k in ('question_id', 'claim', 'quote', 'confidence')):
        raise Invalid('finding_type')
    quote = normal(display(finding['quote']))
    original_quote = None
    for i in range(a, b + 1):
        original = source[i - 1][2]['text']
        # Map each normalized display character back to its original span.
        chars, spans = [], []
        for match in re.finditer(r'\r\n|.', original, re.S):
            for c in display(match.group()):
                if c.isspace():
                    if chars and chars[-1] == ' ':
                        continue
                    c = ' '
                chars.append(c)
                spans.append((match.start(), match.end()))
        at = ''.join(chars).find(quote) if quote else -1
        if at >= 0:
            original_quote = original[spans[at][0]:spans[at + len(quote) - 1][1]]
            break
    if original_quote is None:
        raise Invalid('quote_mismatch')
    result = {k: finding[k] for k in ('question_id', 'claim', 'quote', 'confidence')}
    result['quote'] = original_quote
    result.update({k: v for k, v in x.items() if k != 'ts'})
    result.pop('line')
    result.update(line_start=x['line'], line_end=selected[-1]['line'], raw_line_end=selected[-1]['raw_line'])
    return result


def expand(findings, row_map, chunk):
    source = rows(chunk)
    saved = decode(Path(row_map).read_text())
    expected = {'sha256': hashlib.sha256(Path(chunk).read_bytes()).hexdigest(), 'rows': mapping(source)}
    # JSON true and 1.0 compare equal to 1 in Python, but neither is a line number.
    if saved != expected or any(type(row[key]) is not int for row in saved['rows'].values()
                                for key in ('line', 'raw_line')):
        raise Invalid('map_mismatch')
    accepted, rejected = [], collections.Counter()
    for value in Path(findings).read_text().split('\n'):
        if not value:
            continue
        try:
            finding = decode(value)
            if finding == {'question_id': 'NONE'}:
                accepted.append(finding)
            else:
                accepted.append(expand_one(finding, source, saved['rows']))
        except Invalid as error:
            rejected[str(error)] += 1
    return accepted, dict(rejected)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest='command', required=True)
    p = commands.add_parser('pack')
    p.add_argument('chunk'); p.add_argument('out'); p.add_argument('--lossless', action='store_true')
    p = commands.add_parser('expand')
    p.add_argument('findings'); p.add_argument('row_map'); p.add_argument('chunk')
    args = parser.parse_args()
    try:
        if args.command == 'pack':
            print(json.dumps(pack(args.chunk, args.out, args.lossless)))
        else:
            accepted, rejected = expand(args.findings, args.row_map, args.chunk)
            for finding in accepted:
                print(json.dumps(finding))
            print(json.dumps({'accepted': len(accepted), 'rejected': rejected}), file=sys.stderr)
            return int(bool(rejected))
    except (ValueError, OSError, UnicodeError):
        print('reader_pack: invalid input or output; no input text logged', file=sys.stderr)
        return 2
    return 0


if __name__ == '__main__':
    sys.exit(main())
