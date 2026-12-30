"""R2 N2/N3: `gh api` argv read with gh's own (pflag) rules, endpoints as gh requests them,
and GraphQL mutations denied unless they are routine review/comment traffic."""
import shlex
import unittest
from test_commands import ROOT  # noqa: F401  (puts hooks/ on sys.path)
from test_false_positives import decide


def parsed(argv):
    from gh_policy import parse_api
    try:
        return parse_api(argv)
    except ValueError as exc:
        return 'refused: ' + str(exc)


class ApiArgv(unittest.TestCase):
    def test_escape_sequences_preserve_the_request(self):
        from gh_policy import operations
        flag = '--allow-escape-sequences'
        with self.subTest(command='job logs'):
            self.assertEqual(decide(f'gh api {flag} repos/acme/widget/actions/jobs/123456789012/logs | tail -2 | cut -c1-120'), 'allow')
        for endpoint, options, verdict in [
            ('repos/o/r', '-X GET', 'allow'),
            ('repos/o/r/issues', '-f title=test', 'allow'),
            ('repos/o/r', '-X DELETE', 'deny'),
            ('repos/o/r', '--method PATCH', 'deny'),
            ('repos/o/r', '-f description=test', 'deny'),
            ('repos/o/r', '-F private=true', 'deny'),
            ('repos/o/r', '--input body.json', 'deny'),
            ('graphql', "-f query='mutation{createRef(input:{}){clientMutationId}}'", 'deny'),
        ]:
            for first, second in [(endpoint, options), (options, endpoint)]:
                for args in [f'{flag} {first} {second}', f'{first} {flag} {second}', f'{first} {second} {flag}']:
                    with self.subTest(args=args):
                        self.assertEqual(decide('gh api ' + args), verdict)
                        self.assertEqual(operations(['api', *shlex.split(args)], '.'),
                                         operations(['api', *shlex.split(f'{first} {second}')], '.'))

    def test_escape_sequences_only_as_exact_api_flag(self):
        for command in ['gh api --allow-escape-sequences=x repos/o/r',
                        'gh api --allow-escape-seq repos/o/r',
                        'gh api --allow-escape-sequences --bogus repos/o/r',
                        'gh repo edit --allow-escape-sequences --help']:
            with self.subTest(command=command):
                self.assertEqual(decide(command), 'deny')

    def test_short_flag_clusters_take_the_rest_or_the_next_word(self):
        from gh_policy import parse_api
        for argv, method in [(['-iX', 'DELETE', 'repos/o/r'], 'DELETE'), (['-iXDELETE', 'repos/o/r'], 'DELETE'),
                             (['-X=PATCH', 'repos/o/r'], 'PATCH'), (['--method=put', 'repos/o/r'], 'put'),
                             (['--method', 'POST', 'repos/o/r'], 'POST'), (['repos/o/r'], None)]:
            with self.subTest(argv=argv):
                self.assertEqual(parsed(argv)[:2], (method, ['repos/o/r']))
        self.assertEqual(parse_api(['-Fprivate=true', 'repos/o/r'])[2], [(True, 'private=true')])
        self.assertEqual(parse_api(['-if', 'body=x', 'repos/o/r'])[2], [(False, 'body=x')])
        self.assertEqual(parse_api(['repos/o/r', '--input', '-'])[3], '-')
        self.assertEqual(parse_api(['--', '-weird'])[1], ['-weird'])
        for argv in [['--bogus', 'repos/o/r'], ['-Z', 'repos/o/r'], ['repos/o/r', '-X'], ['-i']]:
            with self.subTest(argv=argv), self.assertRaises(ValueError):
                parse_api(argv)

    def test_clustered_methods_reach_the_settings_check(self):
        for command in ['gh api -iX DELETE repos/o/r', 'gh api -iXPATCH repos/o/r -F private=true',
                        'gh api -H "X-HTTP-Method-Override: DELETE" -X POST repos/o/r/git/refs/heads/topic']:
            with self.subTest(command=command):
                self.assertEqual(decide(command), 'deny')
        self.assertEqual(decide('gh api -iX GET repos/o/r'), 'allow')
        self.assertEqual(decide('gh api -X POST repos/o/r/git/refs -f ref=refs/heads/topic -f sha=1'), 'allow')

    def test_substitution_closer_ends_argv(self):
        for command in ['v=$(git push origin topic)', 'v=$(gh api -X POST repos/o/r/pulls/1/comments -f body=x)']:
            with self.subTest(command=command):
                self.assertEqual(decide(command), 'allow')

    def test_split_endpoint_denies_only_when_it_could_write(self):
        self.assertEqual(decide('gh api repos/o/r/pulls extra'), 'allow')
        self.assertEqual(decide('gh api -X POST repos/o/r/pulls extra'), 'deny')


class Endpoints(unittest.TestCase):
    def test_query_and_fragment_are_not_the_route(self):
        from gh_policy import endpoint_path
        self.assertEqual(endpoint_path('repos/o/r/branches/main/protection?x=1'), 'repos/o/r/branches/main/protection')
        self.assertEqual(endpoint_path('repos/o/r/transfer#x'), 'repos/o/r/transfer')
        self.assertEqual(endpoint_path('https://api.github.com/repos/o/r?x=1'), 'repos/o/r')
        for command in ["gh api -X DELETE 'repos/o/r/branches/main/protection?x=1'",
                        "gh api -X PUT 'repos/o/r/actions/permissions#x'"]:
            with self.subTest(command=command):
                self.assertEqual(decide(command), 'deny')

    def test_dot_segments_and_unknown_hosts_deny(self):
        from gh_policy import endpoint_path
        for value in ['repos/o/r/pulls/../hooks', 'repos/o/r/./hooks', 'repos/o/r/pulls/%2e%2e/keys',
                      'https://other.localhost/repos/o/r', 'https:///repos/o/r']:
            with self.subTest(value=value), self.assertRaises(ValueError):
                endpoint_path(value)


class GraphQL(unittest.TestCase):
    def test_mutation_fields_read_the_top_level_selection(self):
        from gh_policy import mutation_fields
        self.assertEqual(mutation_fields('mutation($t:ID!){resolveReviewThread(input:{threadId:$t}){thread{id}}}'),
                         ['resolveReviewThread'])
        self.assertEqual(mutation_fields('mutation M { a: addComment(input:{body:"x"}) { x } }'), ['addComment'])
        self.assertEqual(mutation_fields('mutation @d { updateRefs(input:{}) { x } }'), ['updateRefs'])
        self.assertEqual(mutation_fields('query{viewer{login}} mutation{addReaction(input:{}){x} deleteRef(input:{}){x}}'),
                         ['addReaction', 'deleteRef'])
        self.assertEqual(mutation_fields('{repository(owner:"o",name:"r"){id}}'), [])
        for document in ['mutation{...F} fragment F on Mutation{x}', 'mutation{ ... on Mutation {x} }', 'mutation{a(']:
            with self.subTest(document=document):
                self.assertIsNone(mutation_fields(document))

    def test_unknown_header_tokens_and_stray_keywords_are_unreadable(self):
        """An operation header is a keyword or `{`; anything else, or a `mutation` that is not
        an operation keyword, makes the document unreadable (and a mutation document denies)."""
        from gh_policy import mutation_fields
        for document in ['% mutation{a(input:{}){x}}', 'query mutation {a}', '{a} ! mutation{b}', '{mutation}',
                         'mutation M % {deleteRef(input:{}){x}}', 'Mutation {deleteRef(input:{}){x}}',
                         '{a 1mutation}']:  # glued to a digit: the raw-word floor misses it, the token count does not
            with self.subTest(document=document):
                self.assertIsNone(mutation_fields(document))
        self.assertEqual(mutation_fields('query Q($a: Int = 1) @d {a} fragment F on T {b}'), [])
        self.assertEqual(mutation_fields('subscription {a} mutation M {addReaction(input:{}){x}}'), ['addReaction'])

    def test_lexer_follows_graphql_line_terminators_and_block_string_escapes(self):
        """A comment ends at any line terminator and a string never spans one; inside a block
        string the only escape is a backslash before three quotes, so a backslash run before
        the closing quotes does not close it."""
        from gh_policy import _GQL
        for document in ['#c\rquery', '#c\r\nquery', '#c\nquery']:
            with self.subTest(document=document):
                self.assertEqual(_GQL.findall(document)[1:], ['query'])
        self.assertEqual(_GQL.findall('"a\rb"')[0], '"')
        self.assertEqual(_GQL.findall(r'"""a\""" b""" c'), [r'"""a\""" b"""', 'c'])
        self.assertEqual(_GQL.findall(r'"""a\\""" b""" c'), [r'"""a\\""" b"""', 'c'])
        self.assertEqual(_GQL.findall(r'"""a\b""" c'), [r'"""a\b"""', 'c'])

    def test_a_mutation_word_the_reader_did_not_consume_is_unreadable(self):
        """Floor: more raw `mutation` words than operation keywords read means the document
        hides one (in a string or comment); unreadable, so a mutation document denies."""
        from gh_policy import mutation_fields
        for document in ['{a(s:"mutation")}', 'mutation{addComment(input:{body:"mutation"}){x}}',
                         '{a} # mutation{b}', '{a(s:"""mutation""")}']:
            with self.subTest(document=document):
                self.assertIsNone(mutation_fields(document))
        self.assertEqual(mutation_fields('{a(s:"clientMutationId")}'), [])
        self.assertEqual(decide("gh api graphql -f query='{viewer{login}} # mutation'"), 'deny')

    def test_route_keywords_are_casefolded(self):
        from gh_policy import settings_path
        self.assertTrue(settings_path('REPOS/o/r/HOOKS', 'POST'))
        self.assertTrue(settings_path('Repos/o/r/Branches/main/Protection', 'PUT'))
        self.assertEqual(decide("gh api GraphQL -f query='mutation{createRef(input:{}){clientMutationId}}'"), 'deny')

    def test_mutations_deny_unless_routine_review_traffic(self):
        self.assertEqual(decide("gh api graphql -f query='mutation{addComment(input:{subjectId:1,body:2}){clientMutationId}}'"), 'allow')
        # A discussion comment is the same routine traffic as an issue comment.
        self.assertEqual(decide("gh api graphql -f query='mutation{addDiscussionComment(input:{discussionId:1,body:2}){clientMutationId}}'"), 'allow')
        for command in ["gh api graphql -f query='mutation{deleteDiscussion(input:{id:1}){clientMutationId}}'",
                        "gh api graphql -f query='mutation{updateDiscussion(input:{discussionId:1,body:2}){clientMutationId}}'",
                        "gh api graphql -f query='mutation{deleteDiscussionComment(input:{id:1}){clientMutationId}}'"]:
            with self.subTest(command=command):
                self.assertEqual(decide(command), 'deny')
        for command in ["gh api graphql -f query='mutation{updateRefs(input:{repositoryId:1,refUpdates:[]}){clientMutationId}}'",
                        "gh api graphql -f query='mutation{updateRepositoryWebCommitSignoffSetting(input:{}){clientMutationId}}'",
                        "gh api graphql -f query='mutation{createRef(input:{}){clientMutationId}}'",
                        "gh api graphql -f query='mutation{...F} fragment F on Mutation{addComment(input:{}){x}}'"]:
            with self.subTest(command=command):
                self.assertEqual(decide(command), 'deny')

    def test_documents_read_from_files_are_opaque(self):
        for command in ['gh api graphql -F query=@mutation.graphql', 'gh api graphql -F query=@-',
                        'gh api graphql -Fquery=@q.graphql', 'gh api graphql --field=query=@q.graphql',
                        'gh api graphql --input body.json']:
            with self.subTest(command=command):
                self.assertEqual(decide(command), 'deny')
        # -f sends the literal text "@x"; typed variables from files are values, not the document
        self.assertEqual(decide('gh api graphql -f query=@x'), 'allow')
        self.assertEqual(decide("gh api graphql -f query='query($b:String!){viewer{login}}' -F b=@body.md"), 'allow')


if __name__ == '__main__':
    unittest.main()
