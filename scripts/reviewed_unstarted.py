"""Verify one non-required Actions failure. Comment bodies are data, never shell input.

The two unedited PR comments are, in order (replace the angle-bracket fields):

Hand-run passed: <check> @ <sha> run <run>/<attempt> check <check-id>
Command: <actual command>

Approve reviewed unstarted check: <check> @ <sha> run <run>/<attempt> check <check-id> evidence <comment-id>

GitHub authenticates the EtanHey account. It cannot distinguish its human and agent users.
"""
import re
import time
from datetime import datetime


COMMENTS = """
query($owner: String!, $repo: String!, $pr: Int!) {
  repository(owner: $owner, name: $repo) {
    nameWithOwner visibility isPrivate
    pullRequest(number: $pr) {
      number headRefOid
      comments(last: 100) {
        totalCount
        nodes { fullDatabaseId body lastEditedAt createdAt isMinimized author { __typename login } }
      }
    }
  }
}
"""
BILLING = re.compile(
    r'The job was not started because recent account payments have failed or your spending limit '
    r"""needs to be increased\.(?: Please check the (['"])Billing & plans\1 section in your settings\.?)?"""
)


def ensure(condition, reason):
    if not condition:
        raise ValueError('reviewed unstarted check refused: ' + reason)


def one(rows, reason):
    matches = list(rows)
    ensure(len(matches) == 1, reason)
    return matches[0]


def verify_comments(read, args, label, evidence, approval):
    owner, repo = args.repo.split('/')
    response = read('graphql', '-f', f'query={COMMENTS}', '-f', f'owner={owner}',
                    '-f', f'repo={repo}', '-F', f'pr={args.pr}')
    ensure(not response.get('errors'), 'incomplete comment query')
    source = response['data']['repository']
    ensure(source['nameWithOwner'].lower() == args.repo.lower() and source['isPrivate'] is True
           and source['visibility'] == 'PRIVATE', 'expected private repository')
    pull = source['pullRequest']
    ensure(pull['number'] == args.pr and pull['headRefOid'] == args.head, 'PR changed')
    page = pull['comments']
    rows = page['nodes']
    ensure(isinstance(rows, list) and len(rows) == page['totalCount'], 'incomplete PR comments')

    def comment(number):
        row = one((r for r in rows if str(r['fullDatabaseId']) == number), 'missing or ambiguous comment')
        ensure(row['lastEditedAt'] is None and row['isMinimized'] is False, 'edited or hidden comment')
        return row

    hand, owner = comment(evidence), comment(approval)
    lines = hand['body'].splitlines()
    ensure(len(lines) == 2 and lines[0] == f'Hand-run passed: {label}'
           and lines[1].startswith('Command: '), 'expected successful hand-run and command')
    command = lines[1][len('Command: '):].strip()
    ensure(re.match(r'[\w./]', command) and command.casefold() not in
           {'n/a', 'none', '...', 'tbd', 'command', 'unknown', 'todo', 'pass', 'success'},
           'missing hand-run command')
    ensure(owner['author']['__typename'] == 'User' and owner['author']['login'] == 'EtanHey'
           and all(re.fullmatch(r'\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ', r['createdAt']) for r in (hand, owner))
           and hand['createdAt'] < owner['createdAt']
           and owner['body'] == f'Approve reviewed unstarted check: {label} evidence {evidence}',
           'expected subsequent gate-owner approval of this evidence')


def verify_execution(joined, fresh, jobs, run):
    """pr-watch substitutes the job for the check when their IDs match."""
    common = ('id', 'name', 'head_sha', 'status', 'conclusion', 'started_at')
    ensure(all(fresh[k] == joined[k] for k in (*common, 'app'))
           and fresh['check_suite']['id'] == run['check_suite_id']
           and type(fresh['output']['annotations_count']) is int and fresh['output']['annotations_count'] == 1,
           'check changed or missing annotation')
    if not jobs:
        ensure(fresh['started_at'] is None and fresh['check_suite'] == joined['check_suite']
               and 'run_id' not in joined, 'expected unstarted check without jobs')
        return

    # GitHub can stamp a refused job as started at creation. Neither its
    # duration nor its timestamps establish that a runner did no work.
    job = one(jobs, 'multiple jobs')
    fields = (*common, 'run_id', 'run_attempt', 'created_at', 'completed_at',
              'runner_id', 'runner_group_id', 'runner_name', 'runner_group_name', 'steps')
    ensure(all(type(job[k]) is type(joined[k]) and job[k] == joined[k] for k in fields)
           and job['run_id'] == run['id'] and job['run_attempt'] == run['run_attempt']
           and type(job['run_id']) is int and type(job['run_attempt']) is int,
           'missing or changed job identity')
    ensure(all(type(job[k]) is int and job[k] == 0 for k in ('runner_id', 'runner_group_id'))
           and job['runner_name'] == job['runner_group_name'] == '' and job['steps'] == [],
           'job assignment or execution cannot be excluded')
    ensure(job['created_at'] == job['started_at'] and job['completed_at'] == fresh['completed_at'],
           'inconsistent check and job timestamps')
    try:
        created, completed = (datetime.strptime(job[k], '%Y-%m-%dT%H:%M:%SZ')
                              for k in ('created_at', 'completed_at'))
    except ValueError:
        raise ValueError('reviewed unstarted check refused: invalid job timestamp') from None
    ensure(created <= completed, 'inconsistent job timestamps')


def review(args, before, checks, required_ids, selection, watch, deadline):
    name, evidence, approval = selection
    ensure(name and name.isprintable() and name == name.strip() and evidence != approval
           and all(re.fullmatch('[1-9][0-9]*', value) for value in (evidence, approval)),
           'specify one check and two distinct comment IDs')
    ensure(before.get('mergeable') == 'MERGEABLE' and before.get('mergeStateStatus') in ('CLEAN', 'UNSTABLE'),
           'GitHub merge protection or mergeability unresolved')

    def read(*argv):
        return watch['gh_json'](['api', *argv], timeout=max(.001, deadline - time.monotonic()))

    def complete(path, key):
        # Never interpret a partial page or missing envelope as absence of work.
        page = read(f'repos/{args.repo}/{path}' + ('&' if '?' in path else '?') + 'per_page=100')
        rows = page[key]
        ensure(type(page['total_count']) is int and isinstance(rows, list)
               and len(rows) == page['total_count'], 'incomplete Actions data')
        return rows

    try:
        check = one((r for r in checks if r.get('context', r.get('name')) == name),
                    'missing or ambiguous named check')
        workflow = one((r for r in checks if r.get('_kind') == 'workflow'
                        and r['workflow_id'] == check['workflow_id']), 'missing workflow')
        ensure(all(r is check or r is workflow or r.get('workflow_id') != check['workflow_id']
                   for r in checks), 'other check or job in workflow')
        ensure(id(check) not in required_ids and 'context' not in check and '_kind' not in check
               and check['app']['id'] == 15368 and check['app']['slug'] == 'github-actions'
               and check['head_sha'] == args.head
               and all(row['status'] == 'completed' and row['conclusion'] == 'failure'
                       for row in (check, workflow)), 'expected non-required unstarted Actions failure')
        run_id, check_id = workflow['id'], check['id']
        ensure(all(type(i) is int and i > 0 for i in (run_id, check_id, check['workflow_id'])),
               'invalid Actions identity')
        # Read the raw check again: a joined job has no check_suite.
        rows = complete(f'commits/{args.head}/check-runs?filter=all', 'check_runs')
        fresh = one((r for r in rows if r['name'] == name or r['id'] == check_id), 'ambiguous check source')
        suite = fresh['check_suite']['id']
        ensure(type(suite) is int and suite > 0 and type(fresh['id']) is int
               and all(r is fresh or r['check_suite']['id'] != suite for r in rows), 'ambiguous check suite')
        runs = complete(f'actions/runs?head_sha={args.head}', 'workflow_runs')
        run = one((r for r in runs if r['workflow_id'] == check['workflow_id']
                   or r['check_suite_id'] == suite or r['id'] == run_id), 'ambiguous workflow run')
        ensure(run['id'] == run_id and run['workflow_id'] == check['workflow_id']
               and run['check_suite_id'] == suite and run['name'] == workflow['workflowName']
               and run['head_sha'] == args.head and run['event'] == 'pull_request'
               and run['status'] == 'completed' and run['conclusion'] == 'failure'
               and type(run['run_attempt']) is int and type(workflow['run_attempt']) is int
               and run['run_attempt'] == workflow['run_attempt'] == 1
               and run['repository']['full_name'].lower() == args.repo.lower()
               and run['head_repository']['full_name'].lower() == args.repo.lower(), 'wrong run or attempt')
        pr = one(run['pull_requests'], 'ambiguous run PR')
        ensure(pr['number'] == args.pr and pr['head']['sha'] == args.head
               and pr['base']['ref'] == before['baseRefName'], 'wrong run PR or head')
        jobs = complete(f'actions/runs/{run_id}/jobs?filter=all', 'jobs')
        verify_execution(check, fresh, jobs, run)
        annotation = one(read(f'repos/{args.repo}/check-runs/{check_id}/annotations'), 'ambiguous annotation')
        ensure(annotation['annotation_level'] == 'failure' and BILLING.fullmatch(annotation['message']),
               'GitHub did not report a billing refusal')
        label = f'{name} @ {args.head} run {run_id}/1 check {check_id}'
    except (AttributeError, KeyError, TypeError, IndexError):
        raise ValueError('reviewed unstarted check refused: missing or malformed GitHub data') from None

    # Re-read after the remaining gates. Edits, removals, and head movement invalidate approval.
    def confirm():
        try:
            verify_comments(read, args, label, evidence, approval)
        except (AttributeError, KeyError, TypeError, IndexError):
            raise ValueError('reviewed unstarted check refused: incomplete comment data') from None
        return (f'AUDIT reviewed-unstarted {args.repo}#{args.pr} head={args.head} run={run_id}/1 check={check_id} '
                f'evidence={evidence} approval={approval} account=EtanHey')

    confirm()
    return {id(check), id(workflow)}, confirm
