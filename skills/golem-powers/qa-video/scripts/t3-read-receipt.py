#!/usr/bin/env python3
"""Record parent-attested per-image coverage backed by exported T3 attachment activity."""
import importlib.util
import json
from pathlib import Path
import sys

spec = importlib.util.spec_from_file_location('policy', Path(__file__).with_name('reader-policy.py'))
policy = importlib.util.module_from_spec(spec)
spec.loader.exec_module(policy)


def record(work, activity_path, send_path, findings_path, *, named_model=None, provider="claudeAgent", override_reason=None):
    work = Path(work).resolve()
    activity = json.loads(Path(activity_path).read_text())
    send = json.loads(Path(send_path).read_text())
    findings = json.loads(Path(findings_path).read_text())
    if not isinstance(findings, dict) or not 1 <= len(findings) <= 15:
        raise ValueError('empty findings map')
    admission = policy.validate(work/'visual/cost-admission.json', list(findings))
    thread = activity['thread']
    run = next(r for r in activity['recentRuns'] if r['runId'] == send['runId'])
    role_spec = importlib.util.spec_from_file_location('visual', Path(__file__).with_name('visual-gather.py'))
    visual = importlib.util.module_from_spec(role_spec)
    role_spec.loader.exec_module(visual)
    model = json.loads(visual.roles_file().read_text())['roles']['claude.subagent.cheap']['model']
    if named_model or provider != 'claudeAgent':
        if not named_model or not override_reason or not override_reason.strip():
            raise ValueError('named reader override requires model and requesting brief reason')
        model = named_model
    if (thread['threadId'] != send['threadId'] or thread['relationshipToParent'] != 'subagent'
            or run['status'] != 'completed' or run['model'] != model
            or run.get('executedModel') != model or run['providerInstanceId'] != provider):
        raise ValueError('completed role-pinned child required')
    from datetime import datetime
    started = int(datetime.fromisoformat(run['requestedAt'].replace('Z', '+00:00')).timestamp()*1e9)
    if started < admission['started_ns']:
        raise ValueError('stale child run')
    if activity.get('hasMore') or activity.get('earlierPosition') is not None:
        raise ValueError('complete activity export required')
    items = [i for i in activity['items'] if i['runId'] == send['runId']]
    if any(i['type'] == 'tool_call' or i['type'].startswith('tool_') for i in items):
        raise ValueError('reader used tools')
    if not any(i.get('messageId') == send['messageId'] and i['type'] == 'user_message' for i in items):
        raise ValueError('attachment message missing')
    responses = [i for i in items if i['type'] == 'assistant_message']
    if not responses or any(i.get('textTruncated') for i in responses):
        raise ValueError('complete child findings required')
    body = '\n'.join(i.get('text') or '' for i in responses)
    if not body.strip() or body.strip() == 'READY FOR ATTACHMENT':
        raise ValueError('no image read')
    successful = {}
    for image, finding in findings.items():
        if not isinstance(finding, str) or not finding.strip():
            raise ValueError('nonempty per-image finding required')
        if not finding.strip().upper().startswith('NOT DETERMINED'):
            successful[image] = admission['image_sha256'][image]
    # Same-user evidence and per-image attestation, not authenticated perception.
    row = {'run_id': admission['run_id'], 'exit_code': 0, 'read_count': len(successful),
           'image_sha256': successful, 'provider': 't3-attachment', 'model': model,
           'child_link': thread['link'], 'child_run_id': send['runId'],
           'source_activity': activity, 'source_send': send, 'findings': findings,
           'override_reason': override_reason, 'reader_provider': provider,
           'window_estimated_usd': round(len(findings)*admission['price_per_sheet_usd'],6),
           'whole_run_estimated_usd': admission['estimated_usd'],
           'authorized_ceiling_usd': policy.authorization(admission),
           'coverage_scope': 'parent attestation backed by completed T3 attachment run'}
    import hashlib
    key = hashlib.sha256(send['runId'].encode()).hexdigest()[:24]
    path = work/'helper-receipts'/f't3-{key}.json'
    policy.save(path, row)
    return path


if __name__ == '__main__':
    try:
        import argparse
        parser = argparse.ArgumentParser(description=__doc__)
        for arg in ['work', 'activity', 'send', 'findings']:
            parser.add_argument(arg)
        parser.add_argument('--named-model')
        parser.add_argument('--provider', default='claudeAgent')
        parser.add_argument('--override-reason')
        args = parser.parse_args()
        print(record(args.work, args.activity, args.send, args.findings,
                     named_model=args.named_model, provider=args.provider, override_reason=args.override_reason))
    except (OSError, ValueError, KeyError, TypeError, StopIteration) as error:
        print(f'NEEDS_READERS: {error}', file=sys.stderr)
        sys.exit(3)
