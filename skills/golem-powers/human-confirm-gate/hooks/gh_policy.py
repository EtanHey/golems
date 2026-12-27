"""GitHub settings routes; ordinary PR/issue mutations remain unguarded."""
import re
from urllib.parse import urlsplit, unquote

BUILTINS = {'api', 'repo', 'pr', 'issue', 'release', 'run', 'workflow', 'auth', 'alias',
            'browse', 'codespace', 'completion', 'config', 'extension', 'gist', 'gpg-key',
            'label', 'org', 'project', 'search', 'secret', 'ssh-key', 'status', 'variable',
            'help', 'attestation', 'cache', 'ruleset', 'version', '--version', '--help'}


def endpoint_path(value):
    """The route gh requests: host checked, query/fragment dropped, never a dot segment."""
    if value.lower().startswith(('http://', 'https://')):
        url = urlsplit(value)
        if (url.hostname or '').lower() != 'api.github.com':
            raise ValueError('unknown GitHub API host')
        value = url.path
    path = re.sub('/+', '/', unquote(value.split('#', 1)[0].split('?', 1)[0])).strip('/')
    if any(part in ('.', '..') for part in path.split('/')):
        raise ValueError('dot segment in GitHub API route')
    return path


# gh api flags (pflag): value-taking shorthands consume the rest of their cluster or the next word.
API_SHORT = {'X': 'method', 'F': 'field', 'f': 'raw-field', 'H': 'header', 'q': 'jq', 't': 'template', 'p': 'preview'}
API_VALUE = set(API_SHORT.values()) | {'input', 'hostname', 'cache'}
API_BOOL = {'include', 'paginate', 'slurp', 'silent', 'verbose', 'help'}


def parse_api(args):
    """(method or None, positionals, [(typed, 'key=value')], input file or None) for `gh api` argv."""
    method, fields, source, positional, i, override = None, [], None, [], 0, False
    while i < len(args):
        arg = args[i]; i += 1
        if not arg.strip(): continue  # a backslash-newline continuation left as a word
        if arg[0] == '\n' and arg.lstrip('\n').startswith('-'): arg = arg.lstrip('\n')
        if arg == '--':
            positional += args[i:]; break
        pairs = []
        if arg.startswith('--'):
            if arg == '--allow-escape-sequences': continue  # exact display flag only, no attached value
            name, eq, value = arg[2:].partition('=')
            if name in API_BOOL: continue
            if name not in API_VALUE: raise ValueError('unknown gh api flag')
            if not eq:
                if i >= len(args): raise ValueError('missing gh api flag value')
                value = args[i]; i += 1
            pairs.append((name, value))
        elif arg.startswith('-') and len(arg) > 1:
            j = 1
            while j < len(arg):
                char = arg[j]; j += 1
                if char == 'i': continue
                if char not in API_SHORT: raise ValueError('unknown gh api flag')
                value, j = arg[j:], len(arg)
                if value.startswith('='): value = value[1:]
                elif not value:
                    if i >= len(args): raise ValueError('missing gh api flag value')
                    value = args[i]; i += 1
                pairs.append((API_SHORT[char], value))
        else:
            positional.append(arg)
        for name, value in pairs:
            if name == 'method': method = value
            elif name == 'header' and 'override' in value.partition(':')[0].lower():
                override = True
            elif name in ('field', 'raw-field'): fields.append((name == 'field', value))
            elif name == 'input': source = value
    if not positional: raise ValueError('gh api needs an endpoint')
    # A method-override header lets the server honour another method: unknown.
    return '$OVERRIDE' if override else method, positional, fields, source


# Routine review/comment traffic. Every other GraphQL mutation needs a token.
SAFE_MUTATIONS = {
    'addComment', 'addDiscussionComment', 'updateIssueComment', 'addPullRequestReview', 'submitPullRequestReview',
    'updatePullRequestReview', 'addPullRequestReviewComment', 'updatePullRequestReviewComment',
    'addPullRequestReviewThread', 'addPullRequestReviewThreadReply', 'resolveReviewThread',
    'unresolveReviewThread', 'addReaction', 'removeReaction', 'minimizeComment', 'unminimizeComment',
    'requestReviews', 'markPullRequestReadyForReview', 'convertPullRequestToDraft',
    'addLabelsToLabelable', 'removeLabelsFromLabelable'}
# GraphQL's own lexer rules: a comment ends at any line terminator (LF, CR), a
# string never spans one, and the only escape in a block string is \""".
_GQL = re.compile(r'"""(?:\\"""|(?!""")[\s\S])*"""|"(?:[^"\\\n\r]|\\.)*"|#[^\n\r]*|\.\.\.|[_A-Za-z][_0-9A-Za-z]*|[{}()\[\]:$!=@]|[^\s,]')


def mutation_fields(document):
    """Top-level field names of every mutation operation in a GraphQL document;
    None when the document cannot be read that far: fragments, bad nesting, an
    operation that does not open with a keyword or `{`, a header token that is
    not GraphQL, or a `mutation` word that is not an operation keyword. The
    floor: any `mutation` in the raw text that was not read as a keyword (one
    inside a string or comment) is unreadable too, whatever the lexer saw."""
    document = document.replace('\ue000', '{').replace('\ue001', '}')
    tokens = [t for t in _GQL.findall(document) if not t.startswith(('#', '"'))]
    names, i = [], 0

    def skip(i, open_, close):
        depth = 0
        while i < len(tokens):
            depth += (tokens[i] == open_) - (tokens[i] == close); i += 1
            if depth == 0: return i
        raise ValueError('unbalanced GraphQL')
    keywords = 0
    try:
        while i < len(tokens):
            if tokens[i] not in ('query', 'mutation', 'subscription', 'fragment', '{'):
                return None  # e.g. an ignored-class or stray token before the keyword
            mutation = tokens[i] == 'mutation'; keywords += mutation
            while i < len(tokens) and tokens[i] != '{':
                if tokens[i] != '(' and not re.fullmatch(r'[_A-Za-z]\w*|[@:!=\[\]$]', tokens[i]):
                    return None
                i = skip(i, '(', ')') if tokens[i] == '(' else i + 1
            if i == len(tokens): break
            if not mutation:
                i = skip(i, '{', '}'); continue
            i += 1
            while tokens[i] != '}':
                if tokens[i] == '...' or not re.fullmatch(r'[_A-Za-z]\w*', tokens[i]): return None
                name, i = tokens[i], i + 1
                if tokens[i] == ':': name, i = tokens[i + 1], i + 2
                names.append(name)
                while tokens[i] in ('(', '@') or tokens[i - 1] == '@':
                    i = skip(i, '(', ')') if tokens[i] == '(' else i + 1
                if tokens[i] == '{': i = skip(i, '{', '}')
            i += 1
    except (IndexError, ValueError):
        return None
    if len(re.findall(r'\bmutation\b', document)) > keywords: return None
    return names if tokens.count('mutation') == keywords else None


_EXPANSION = re.compile(r'\$\{[^}/]*\}|\$\([^)/]*\)|\$[A-Za-z_][A-Za-z0-9_]*|\$[0-9@*#?$!-]|`[^`/]*`')
# A shell-supplied id below one of these literal families cannot select a settings route.
ID_FAMILIES = {'pulls', 'issues', 'comments', 'reviews', 'commits', 'runs', 'jobs', 'check-runs'}


def id_route(endpoint):
    """A dynamic endpoint as a placeholder route, when every expansion is a
    whole id segment directly under an ID_FAMILIES segment of a literal
    repos/<owner>/<repo> path. Otherwise None: the route itself is unknown."""
    parts = re.sub('/+', '/', endpoint).strip('/').split('/')
    if len(parts) < 5 or parts[0].casefold() != 'repos' or any('$' in p or '`' in p for p in parts[:3]):
        return None
    for k, part in enumerate(parts):
        if '$' in part or '`' in part:
            if not _EXPANSION.fullmatch(part) or parts[k - 1].casefold() not in ID_FAMILIES:
                return None
            parts[k] = '0'
    return '/'.join(parts)


def graphql_dynamic(field, literal_names):
    """Could the shell change this field's GraphQL document? Variables are
    typed JSON values and cannot alter the operation; in the document, a
    `$name` declared as a GraphQL variable is GraphQL syntax only when every
    `$name` in the command is single-quoted (the shell never expands it)."""
    for prefix in ('--field=', '--raw-field=', '-f', '-F'):
        if field.startswith(prefix): field = field[len(prefix):]; break
    key, _, value = field.partition('=')
    if '$' in key or '`' in key: return True
    if key not in ('query', 'operationName'): return False
    declared = set(re.findall(r'\$([A-Za-z_][A-Za-z0-9_]*)\s*:', value)) & set(literal_names)
    value = re.sub(r'\$([A-Za-z_][A-Za-z0-9_]*)(?![A-Za-z0-9_])', lambda m: '' if m[1] in declared else m[0], value)
    return '$' in value or '`' in value


# AIDEV-NOTE: repository writes are settings by default (lead ruling, R2 N5).
# Only routine collaboration traffic is listed; keys, branch renames, security
# features, Actions secrets/variables/permissions, pages, hooks... need a token.
# commits/<sha> has no write endpoint but its comments, so it is routine for every method.
ROUTINE = {'pulls', 'issues', 'comments', 'commits', 'statuses', 'check-runs', 'check-suites', 'dispatches', 'merges', 'forks'}
ROUTINE_ACTIONS = {'runs', 'jobs', 'caches'}  # plus workflows/<id>/dispatches
ROUTINE_GIT = {'blobs', 'trees', 'commits', 'tags'}  # plus creating a ref
ADMIN_ROOTS = {'orgs', 'user', 'teams', 'enterprises', 'admin', 'app', 'applications', 'authorizations', 'installation'}


def settings_path(path, method):
    if method in ('GET', 'HEAD', 'OPTIONS'): return False
    parts = path.casefold().split('/')  # GitHub may fold route keywords: compare folded
    if parts[0] == 'repos' and len(parts) >= 3:
        tail = parts[3:]
    elif parts[0] == 'repositories' and len(parts) >= 2:
        tail = parts[2:]
    else:
        return parts[0] in ADMIN_ROOTS  # account/org administration
    if not tail: return True
    if tail[0] in ROUTINE: return False
    if tail[0] == 'actions':
        return not (tail[1:2] and tail[1] in ROUTINE_ACTIONS or tail[1:2] == ['workflows'] and tail[-1] == 'dispatches')
    if tail[0] == 'git':
        return not (tail[1:2] and tail[1] in ROUTINE_GIT or tail[1:2] in (['refs'], ['ref']) and method == 'POST')
    return True


# Value/boolean flags for the settings verbs already classified below (gh v2.95).
# This reader only proves help: unknown grammar retains normal classification.
_HELP_FLAGS = {
    ('repo', 'edit'): ('description homepage default-branch visibility squash-merge-commit-message add-topic remove-topic', 'dh',
                     'template enable-issues enable-projects enable-wiki enable-discussions enable-merge-commit enable-squash-merge enable-rebase-merge enable-auto-merge enable-advanced-security enable-secret-scanning enable-secret-scanning-push-protection delete-branch-on-merge allow-forking allow-update-branch accept-visibility-change-consequences', ''),
    ('repo', 'delete'): ('', '', 'confirm yes', ''),
    ('repo', 'archive'): ('', '', 'confirm yes', 'y'),
    ('repo', 'unarchive'): ('', '', 'confirm yes', 'y'),
    ('repo', 'rename'): ('', '', 'confirm yes', 'y'),
    ('repo', 'sync'): ('source branch', 'sb', 'force', ''),
    ('repo', 'deploy-key', 'add'): ('title', 't', 'allow-write', 'w'),
    ('repo', 'deploy-key', 'delete'): ('', '', '', ''),
    ('secret', 'set'): ('org env visibility repos body env-file app', 'oevrbfa', 'user no-repos-selected no-store', 'u'),
    ('secret', 'delete'): ('org env app', 'oea', 'user', 'u'),
    ('variable', 'set'): ('org env visibility repos body env-file', 'oevrbf', '', ''),
    ('variable', 'delete'): ('org env', 'oe', '', ''),
    ('ssh-key', 'add'): ('type title', 't', '', ''),
    ('ssh-key', 'delete'): ('', '', 'confirm yes', 'y'),
    ('gpg-key', 'add'): ('title', 't', '', ''),
    ('gpg-key', 'delete'): ('', '', 'confirm yes', 'y'),
    ('workflow', 'disable'): ('', '', '', ''),
}


def help_only(args):
    """A consumed help flag, not a value or an operand after `--`.
    Short value options consume their cluster's remainder or the next word;
    repo edit owns -h as homepage, so its help flag is long-only."""
    size = 3 if args[:2] == ['repo', 'deploy-key'] else 2
    key = tuple(args[:size])
    if key in (('secret', 'remove'), ('variable', 'remove')):
        key = (key[0], 'delete')
    spec = _HELP_FLAGS.get(key)
    if spec is None: return False
    values, short_values, booleans, short_booleans = spec
    values = set(values.split()) | {'repo', 'hostname'}
    booleans = set(booleans.split()) | {'help'}
    short_values += 'R'
    if key != ('repo', 'edit'): short_booleans += 'h'
    truth = {'1', 't', 'T', 'TRUE', 'true', 'True'}
    falsity = {'0', 'f', 'F', 'FALSE', 'false', 'False'}
    help_, i = False, size
    while i < len(args):
        arg = args[i]; i += 1
        if arg == '--': break
        if arg.startswith('--'):
            name, eq, value = arg[2:].partition('=')
            if name in values:
                if not eq:
                    if i == len(args): return False
                    i += 1  # required values include help-looking words
            elif name in booleans:
                if eq and value not in truth | falsity: return False
                if name == 'help': help_ = not eq or value in truth
            else: return False
        elif arg.startswith('-') and len(arg) > 1:
            cluster = arg[1:]
            while cluster:
                char, cluster = cluster[0], cluster[1:]
                if char in short_values:
                    if not cluster:
                        if i == len(args): return False
                        i += 1
                    break
                if char not in short_booleans: return False
                if cluster.startswith('='):
                    value, cluster = cluster[1:], ''
                    if value not in truth | falsity: return False
                    if char == 'h': help_ = value in truth
                elif char == 'h': help_ = True
    return help_


# github/gh-stack v0.1.0 (cmd/*.go). Explicit grammar keeps future verbs and
# flags closed; e.g. --remote --help consumes a value, it does not request help.
_STACK_FLAGS = {
    'view': ('', '', 'json short', 's'),
    'link': ('base remote', '', 'open', ''),
    'push': ('remote', '', '', ''),
    'sync': ('remote', '', 'prune', ''),
    'submit': ('remote', '', 'auto open', ''),
    'merge': ('merge-method', '', 'merge rebase squash yes', 'y'),
    'rebase': ('remote', '', 'abort continue downstack upstack no-trunk preserve-dates committer-date-is-author-date', ''),
    'modify': ('', '', 'abort continue', ''),
    'init': ('base', 'b', '', ''),
    'add': ('message', 'm', 'all update', 'Au'),
    'unstack': ('', '', 'local', ''),
    'alias': ('', '', 'remove', ''),
    **{verb: ('', '', '', '') for verb in
       ('checkout', 'bottom', 'down', 'switch', 'top', 'trunk', 'up', 'feedback', 'list', 'status')},
}
_STACK_FLAGS['delete'] = _STACK_FLAGS['unstack']


class StackRefused(ValueError):
    """A named stack refusal for the hook's plain-message boundary."""


def stack_operations(args, cwd):
    if not args: return []  # root help
    verb, *tail = args
    if verb in ('--help', '-h', '--version', '-v') and not tail: return []
    if verb == 'help':
        if not tail or len(tail) == 1 and tail[0] in _STACK_FLAGS: return []
        verb = tail[0]
    if verb not in _STACK_FLAGS:
        # Escape control characters; never emit a raw shell-provided line.
        raise StackRefused(f"Blocked: unknown gh stack subcommand {verb!r}. Use a supported, literal subcommand.")
    if any('$' in arg or '`' in arg for arg in args):
        raise StackRefused(f"Blocked: gh stack {verb} needs literal arguments so it can be checked safely.")
    values, shorts, booleans, bool_shorts = _STACK_FLAGS[verb]
    values, booleans = set(values.split()), set(booleans.split()) | {'help'}
    bool_shorts += 'h'
    truth, falsity = {'1', 't', 'T', 'TRUE', 'true', 'True'}, {'0', 'f', 'F', 'FALSE', 'false', 'False'}
    flags, i = {}, 0
    while i < len(tail):
        arg = tail[i]; i += 1
        if arg == '--': break
        if arg.startswith('--'):
            name, eq, value = arg[2:].partition('=')
            if name in values:
                if not eq:
                    if i == len(tail): raise StackRefused(f"Blocked: gh stack {verb} is missing a value for --{name}.")
                    value = tail[i]; i += 1
                if name == 'remote' and value.startswith('-'):
                    raise StackRefused(f"Blocked: gh stack {verb} needs a literal remote name, not a Git option.")
            elif name in booleans and (not eq or value in truth | falsity):
                flags[name] = not eq or value in truth
            else:
                raise StackRefused(f"Blocked: unknown gh stack {verb} option {arg!r}.")
        elif arg.startswith('-') and len(arg) > 1:
            cluster = arg[1:]
            while cluster:
                char, cluster = cluster[0], cluster[1:]
                if char in shorts:
                    if not cluster:
                        if i == len(tail): raise StackRefused(f"Blocked: gh stack {verb} is missing a value for -{char}.")
                        i += 1
                    break
                if char not in bool_shorts:
                    raise StackRefused(f"Blocked: unknown gh stack {verb} option -{char!s}.")
                value = True
                if cluster.startswith('='):
                    raw, cluster = cluster[1:], ''
                    if raw not in truth | falsity: raise StackRefused(f"Blocked: invalid gh stack {verb} boolean option.")
                    value = raw in truth
                flags['help' if char == 'h' else char] = value
    if flags.get('help'): return []
    # push/submit/sync call git.Push(..., true, ...): implicit force-with-lease.
    # Do not use the narrow own-branch lease exception: stack members and remote
    # leases are resolved later by the extension, outside this inspection.
    if verb in ('push', 'submit', 'sync'):
        return [dict(class_='force', repo=cwd, refs=args, remote='', stack_command=verb)]
    if verb in ('rebase', 'modify'):
        return [dict(class_='rewrite', repo=cwd, refs=args, stack_command=verb)]
    if verb == 'alias':
        raise StackRefused("Blocked: gh stack alias installs or changes an exec wrapper the gate can't inspect. Use gh stack directly.")
    if verb in ('feedback', 'merge'):
        return [dict(class_='settings', repo=cwd, target=['stack', verb], stack_command=verb)]
    # link uses git.Push(..., false, true); unstack/delete removes tracking and
    # stack membership only, never branches. list/status are reserved read-only
    # names per the lead ruling; v0.1.0 itself rejects those unsupported verbs.
    return []


def operations(args, cwd, literal_names=frozenset(), splits=lambda word: '$' in word or '`' in word):
    original = args
    while args and (args[0] in ('-R', '--repo', '--hostname') or args[0].startswith(('--repo=', '--hostname='))):
        args = args[2:] if '=' not in args[0] else args[1:]
    if not args: return []
    if args[:2] == ['extension', 'exec']:
        if args[2:3] != ['stack']:
            extension = args[2] if len(args) > 2 else '<missing>'
            raise StackRefused(f"Blocked: unknown gh extension exec extension {extension!r}. Only stack has an inspected policy.")
        return stack_operations(args[3:], cwd)
    if args[0] == 'stack': return stack_operations(args[1:], cwd)
    if args[0] not in BUILTINS or '$' in args[0] or '`' in args[0]:
        raise ValueError('unresolved GitHub CLI alias/subcommand')
    if help_only(args) and not any(splits(arg) for arg in args):
        return []  # help text only
    if args[:1] == ['repo']:
        if len(args) < 2: return []
        verb = args[1]
        if '$' in verb or '`' in verb or verb in ('edit', 'sync') and any('$' in a or '`' in a for a in args):
            raise ValueError('dynamic settings subcommand/options')
        guarded = (verb in ('delete', 'archive', 'unarchive', 'rename', 'edit') or  # edit: parity with the root PATCH
                   verb == 'sync' and '--force' in args or
                   verb == 'deploy-key' and any(a in ('add', 'delete') for a in args[2:]))
        if guarded:
            if any('$' in a or '`' in a for a in args): raise ValueError('dynamic settings scope')
            return [dict(class_='settings', repo=cwd, target=args[2:])]
        return []
    # Credentials and security switches outside `gh api`.
    words = set(args[1:])
    if (args[0] in ('secret', 'variable') and words & {'set', 'delete', 'remove'} or
            args[0] in ('ssh-key', 'gpg-key') and words & {'add', 'delete'} or
            args[0] == 'workflow' and 'disable' in words):
        if any('$' in a or '`' in a for a in args): raise ValueError('dynamic settings scope')
        return [dict(class_='settings', repo=cwd, target=args[:2])]
    # PR merge cleanup belongs to git-guardian, including unpinned merges.
    # Keep close-with-delete gated without adding a second approval for merges.
    if args[:2] == ['pr', 'close']:
        i, deletes = 2, False
        while i < len(args):
            arg = args[i]; i += 1
            if arg == '--': break
            if arg in ('--body', '-b', '--body-file', '-F', '--subject', '-t',
                       '--repo', '-R', '--author-email'):
                i += 1
            elif arg.split('=', 1)[0] == '--delete-branch':
                if '=' not in arg or arg.split('=', 1)[1] in ('true', 'True', 'TRUE', '1', 't', 'T'):
                    deletes = True
            elif arg.startswith('-') and not arg.startswith('--'):
                cluster = arg[1:]
                while cluster:
                    char, cluster = cluster[0], cluster[1:]
                    if char in 'bFtR':
                        if not cluster: i += 1
                        break
                    if char == 'd': deletes = True
        if deletes:
            return [dict(class_='delete', repo=cwd, refs=args)]
    if args[0] != 'api': return []
    method, positional, fields, source = parse_api(args[1:])
    # gh defaults to POST once it has parameters or a body file.
    method = (method or ('POST' if fields or source is not None else 'GET')).upper()
    # A shell value can become gh flags: a word led by an expansion, or any
    # expansion that may word-split, makes the method unknown (gh may send it).
    if any(a[:1] in ('$', '`') for a in positional) or any(splits(a) for a in args):
        method = '$UNKNOWN'
    endpoint = positional[0]
    if len(positional) > 1 and method not in ('GET', 'HEAD'):
        raise ValueError('gh api endpoint split across words')  # gh refuses; we cannot read the route
    body = [value for _, value in fields]
    # A typed query read from a file (`@file`, `@-`) is as opaque as --input.
    opaque = source is not None or any(typed and value.partition('=')[0] in ('query', 'operationName')
                                       and value.partition('=')[2].startswith('@') for typed, value in fields)
    if '$' in endpoint or '`' in endpoint:
        if method in ('GET', 'HEAD') and len(positional) == 1: return []  # a literal-led read
        endpoint = id_route(endpoint)
        if endpoint is None: raise ValueError('dynamic API endpoint')
    path = endpoint_path(endpoint)
    # Only the literal, bodyless call has the same scope as gh stack unstack.
    if original == ['api', '-X', 'POST', endpoint] and re.fullmatch(
            r'repos/[A-Za-z0-9-]+/[A-Za-z0-9_.-]+/stacks/[0-9]+/unstack', endpoint):
        return []
    if ('$' in method or '`' in method) and any(settings_path(path, m) for m in ('PATCH', 'DELETE', 'POST', 'PUT')):
        raise ValueError('dynamic settings API method')
    guarded = settings_path(path, method)
    if path.casefold() == 'graphql':
        # Mutations deny by default; routine review/comment ones pass. An opaque
        # document cannot establish that boundary.
        documents = [value.partition('=')[2] for value in body if value.partition('=')[0] == 'query']
        readings = [mutation_fields(document) for document in documents]
        guarded = opaque or any(names is None and re.search(r'\bmutation\b', document) or
                                names and not set(names) <= SAFE_MUTATIONS
                                for document, names in zip(documents, readings))
        if any(graphql_dynamic(value, literal_names) for value in body): raise ValueError('dynamic GraphQL payload')
    if guarded:
        if any('$' in a or '`' in a for a in args): raise ValueError('dynamic settings scope')
        return [dict(class_='settings', repo=cwd, target=path, method=method)]
    return []
