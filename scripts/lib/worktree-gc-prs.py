#!/usr/bin/env python3
"""Validate bounded PR snapshots and categorize stderr without publishing it."""
import json
from pathlib import Path
import re
import subprocess
import sys


class CappedSnapshot(ValueError):
    pass


def category(stderr):
    text = stderr.lower()
    for name, pattern in (
        ('rate-limit', r'rate.?limit|http 429|secondary limit'),
        ('authentication', r'auth|http 401|token|login'),
        ('forbidden', r'http 403|forbidden'),
        ('not-found', r'http 404|not found|could not resolve to a repository'),
        ('network', r'timeout|timed out|connection|network|resolve host|tls'),
    ):
        if re.search(pattern, text):
            return name
    return 'gh-failed'


def open_pages(pages):
    if not isinstance(pages, list) or not pages:
        raise ValueError('incomplete snapshot')
    total = pages[0]['data']['repository']['pullRequests']['totalCount']
    if type(total) is not int or total < 0:
        raise ValueError('incomplete snapshot')
    heads = {}
    for index, page in enumerate(pages):
        prs = page['data']['repository']['pullRequests']
        has_next = index < len(pages) - 1
        if (page.get('errors') or prs['totalCount'] != total or
                prs['pageInfo']['hasNextPage'] is not has_next or
                not isinstance(prs['nodes'], list)):
            raise ValueError('incomplete snapshot')
        for row in prs['nodes']:
            number = row['number']
            if type(number) is not int or number <= 0 or number in heads:
                raise ValueError('invalid number')
            heads[number] = branch_name(row)
    if len(heads) != total:
        raise ValueError('incomplete snapshot')
    return '\n'.join(heads.values())


def branch_name(row):
    branch = row['headRefName']
    if not isinstance(branch, str) or not branch or any(c in branch for c in '\n\r\t'):
        raise ValueError('invalid branch')
    return branch


def snapshot(raw, mode):
    rows = json.loads(raw)
    if mode == 'plan-merged':
        rows = [row for row in rows if row['state'] == 'MERGED']
    if mode == 'open-pages':
        return open_pages(rows)
    if mode == 'open' and isinstance(rows, list) and len(rows) >= 500:
        raise CappedSnapshot('incomplete snapshot')
    if not isinstance(rows, list) or len(rows) >= 500:
        raise ValueError('incomplete snapshot')
    out = []
    for row in rows:
        branch = branch_name(row)
        if mode == 'open':
            if not isinstance(row['number'], int):
                raise ValueError('invalid number')
            out.append(branch)
        else:
            if mode == 'finished':
                if row['state'] not in ('MERGED', 'CLOSED'):
                    raise ValueError('PR not merged or closed')
                out.append(branch + '\t' + row['state'])
                continue
            sha = row['headRefOid']
            if not re.fullmatch('[0-9a-f]{40}', sha):
                raise ValueError('invalid SHA')
            url = row.get('url')
            if url is not None and (not isinstance(url, str) or not
                    re.fullmatch(r'https://github\.com/[a-zA-Z0-9_.-]+/[a-zA-Z0-9_.-]+/pull/[0-9]+', url)):
                raise ValueError('invalid PR URL')
            out.append(branch + '\t' + sha + ('\t' + url if url else ''))
    if mode == 'finished' and not out:
        raise ValueError('no merged or closed PR')
    return '\n'.join(out)


def plan_heads(slug, census):
    """Ask for all census heads together, paging only busy heads."""
    owner, name = slug.split('/')
    branches = sorted({line.removeprefix('branch refs/heads/') for line in census.splitlines()
                       if line.startswith('branch refs/heads/')} | {'(detached)'})
    rows = {branch: {} for branch in branches}
    pending = dict.fromkeys(branches)
    totals = {}
    while pending:
        fields = []
        for i, (branch, cursor) in enumerate(pending.items()):
            fields.append(f'b{i}:pullRequests(headRefName:{json.dumps(branch)},'
                          f'first:100,after:{json.dumps(cursor)})'
                          '{totalCount pageInfo{hasNextPage endCursor} nodes{number headRefName headRefOid state}}')
        query = ('query($owner:String!,$name:String!){repository(owner:$owner,name:$name){'
                 + ' '.join(fields) + '}}')
        request = dict(query=query, variables=dict(owner=owner, name=name))
        raw = subprocess.check_output(['gh', 'api', 'graphql', '--input', '-'],
                                      input=json.dumps(request), text=True)
        data = json.loads(raw)
        if data.get('errors'):
            raise ValueError('incomplete snapshot')
        more = {}
        for i, branch in enumerate(pending):
            page = data['data']['repository'][f'b{i}']
            total = page['totalCount']
            if type(total) is not int or total < 0 or totals.setdefault(branch, total) != total:
                raise ValueError('incomplete snapshot')
            nodes = page['nodes']
            if not isinstance(nodes, list):
                raise ValueError('incomplete snapshot')
            for row in nodes:
                number = row['number']
                if (type(number) is not int or number <= 0 or number in rows[branch]
                        or branch_name(row) != branch or row['state'] not in ('OPEN', 'MERGED', 'CLOSED')):
                    raise ValueError('incomplete snapshot')
                rows[branch][number] = row
            info = page['pageInfo']
            count = len(rows[branch])
            if count > total or info['hasNextPage'] is not (count < total):
                raise ValueError('incomplete snapshot')
            if count < total:
                if not nodes or not info['endCursor']:
                    raise ValueError('incomplete snapshot')
                more[branch] = info['endCursor']
        pending = more
    for branch, records in rows.items():
        print(branch, json.dumps(list(records.values())), sep='\t')


if __name__ == '__main__':
    try:
        if sys.argv[1] == 'plan-heads':
            plan_heads(sys.argv[2], sys.stdin.read())
            sys.exit(0)
        print(category(Path(sys.argv[2]).read_text()) if sys.argv[1] == 'category'
              else snapshot(sys.stdin.read(), sys.argv[1]))
    except CappedSnapshot:
        # Only the legacy repo-wide open list can request a paginated retry.
        sys.exit(2)
    except (OSError, ValueError, KeyError, TypeError, subprocess.SubprocessError) as error:
        known = {"incomplete snapshot", "invalid branch", "invalid number", "PR not merged or closed", "invalid SHA", "invalid PR URL", "no merged or closed PR"}
        reason = str(error) if isinstance(error, ValueError) and str(error) in known else "invalid-response"
        print("pr-state-unproven: " + reason, file=sys.stderr)
        sys.exit(1)
