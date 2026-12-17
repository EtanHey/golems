# Screen one Claude unit

Run from a trusted, reviewed installation. Keep all inputs, the destination
parent and receipts private. The caller supplies one approved pin and its
independently recorded SHA-256. Never derive that expected value from an
unreviewed file at invocation time. The new directory must have an existing
parent in a `docs.local` tree. Use a canonical path without symlinks and a
parent owned by the current user with mode 0700. The producer rechecks
the parent and its identity before publishing.

```sh
python3 -I -B claude_producer.py PIN.json EXPECTED_PIN_SHA256 NEW_DIRECTORY
```

The pin is a per-unit JSON object. Use absolute paths except for the two
index paths relative to the scanner root. See the synthetic example in
`__tests__/test_claude_producer.py`.

| Fields | Required evidence |
| --- | --- |
| `unit`, `unit_id` | Approved label matching `U[0-9]{4}` and exact domain census key |
| `domain`, `cwd` | Census domain and allowed absolute working directory |
| `inventory`, `coverage_sha256`, `edges_sha256` | Domain inventory directory and digests of coverage.json and edges.jsonl. Coverage binds domain-units.jsonl. |
| `prior`, `prior_sha256` | Independent session-inventory.jsonl path and digest |
| `scripts` | Filename to digest for claude_producer.py, condense.py, domain_source.py, view_pack.py, view_owner.py, view_check.py and privacy_gate.py |
| `root`, `scanner_versions` | Trusted scanner root and privacy_gate versions map including grep and gate. The index digest is replaced for each pass. |
| `index` | Object with `built_utc`, `required_since`, `receipt`, `receipt_sha256`, `path`, `sha256` and `historical_sha256`. Rebase the receipt path to the scanner root. Historical comparisons use side/hotvals/HASHES.json. |

## Provider-specific checks

Codex has session metadata, turn context and mirrored message channels.
Its existing producer stays in charge of those units. Claude can reuse a
session ID across native children. The prior file path, native agent ID,
parent unit, unique main identity and native edge must agree. A fork alone
cannot establish parentage. A main unit with an outstanding child in the
prior inventory stays held. Only single-copy M4 main and native units qualify.
The domain census uses `M4`. The prior inventory accepts exactly `M4` and
`m4`, with one unique path match across both spellings.

Every Claude record must agree on the session. Undated bookkeeping uses
the census allowlist. A request snapshot run needs a following dated
record in the same session before the exclusive cutoff. Neither contributes
events. A user message with text starts a turn. A tool result alone stays
in the current turn. User text has mixed provenance. Thinking is counted
and omitted. Unknown blocks, media, incomplete spans, ambiguous identities,
adjudication, uncertainty and broken call links hold the whole unit.

After the usual identity, integrity, media, cutoff and directory checks,
the producer skips a dated row only if the Claude selector yields no events
and the type is one of `queue-operation`, `attachment`, `progress`, `summary`,
`file-history-snapshot`, `api-request-shape`, `api-request` or `system`. A `queue-operation` still needs the
closed field list and one of `enqueue`, `dequeue`, `remove` or `popAll`.
Optional queue content must be a string or a list of text blocks. A `system`
row with an error level or a populated error field still holds at block
validation. Each skip increments `skipped` for
that type and adds no turn, event or body bytes. `skipped_queue` stays equal
to the `queue-operation` count. Text from a skipped row, including an
attachment body, never enters the output. A raw line that contains
`data:image/` or `data:audio/` still holds the unit for media. Dated copies
of the undated bookkeeping types are not on this list.

The Claude events gate cannot see the bodies of `api-request-shape` or
`api-request`. Before consulting it, the producer checks a closed field list.
Both types allow the checked envelope (`type`, `timestamp`, `sessionId`,
`session_id`, `parentSessionId`, `parent_session_id`, `agentId`, `isSidechain`,
`is_subagent`, `cwd`) and an optional `shapeHash`. Only `api-request` also
allows `requestDigest` and `querySource`. Hashes must be 16–128 lowercase
hex digits or a `sha256:` prefix followed by 64 lowercase hex digits.
The source identifier must start with an ASCII letter and contain at most
64 ASCII letters, digits, underscores or hyphens.

Only `api-request-shape` allows optional `version` and `shape`. The version
has one to three numeric parts and an optional suffix. It must fully match
`[0-9]{1,6}(?:\.[0-9]{1,6}){0,2}(?:[-+][0-9A-Za-z.]{1,24})?`.
Because the selector skips the body, the producer checks the entire shape
as structure so free text cannot ride along in a nested field.

- The root is an object. Objects and lists nest at most eight levels including
  the root. Each list has at most 4,096 items.
- Keys fully match `[A-Za-z_][A-Za-z0-9_.:-]{0,63}`. Leaves are integers,
  finite floats, booleans, null or strings matching `[A-Za-z0-9_.:/+-]{0,64}` in full.
- Sorted, compact JSON for the shape must fit in 65,536 bytes.

Any extra field or invalid value holds the unit with `unsupported_record`.

## Outputs

The producer screens complete event bodies, then the source, then twice
screens the source, owner report, packed manifest and every overflow file.
Each pass requires all nine groups with both current and historical indexes.
The complete event bodies and the packed view including overflow must each
fit 300,000 bytes. The owner report and proof files are private sidecars.
The temporary view_check plan tests reconstruction and coverage only.
It makes no claim about a reader having seen the view.

Exit 0 publishes the private directory with checks, preflight, source,
owner, view, scanner receipts and proof. Verify the ordered hashes before
any later use. Reader delivery needs its own authorization. Exit 2 leaves
no new destination. A size deferral or hold reports counts and the first
blocking reason. Scanner failure counts describe the unit, never an
estimate of how many matches occurred. A separate redaction stage can
use the approved input reference to process a held unit in private.
Any transformed candidate needs fresh screening and binding.

## Hold diagnostics and batch counts

By default, exit 2 prints the producer function and line in `at`, closed-list
`record_type` and `block_type` labels (fallback `other`), and three key
presence flags in `record_shape`. Content can be on the row or its message.
Without a row the flags are false. Use the pinned producer version to
interpret line numbers.

The extra names in `DIAGNOSTIC_ONLY_TYPES` identify held rows in reports
and batch counts. They never authorize admission or skipping. Unlisted
record types appear as `other` by default.

`--name-unlisted-types` is off by default. Use it only on a lead's explicit
instruction for the specified holds. It names an unlisted top-level `type`
in `record_type` only when the entire string matches `[a-z][a-z0-9-]{0,39}`.
All other unlisted types remain `other`. Block labels stay closed-list.
No other row values or their lengths are added to the report.

Pass the flag separately to both commands to keep named tags in their own
count buckets. Without the flag, `--counts` groups unlisted tags under
`other` even if the producer named them.

```sh
python3 -I -B claude_producer.py --name-unlisted-types PIN.json EXPECTED_PIN_SHA256 NEW_DIRECTORY
python3 -I -B claude_producer.py --counts --name-unlisted-types < reports.jsonl > counts.json
```

`--name-api-fields` is also off by default. It prints key names and closed
classes only for failures in `validate_api_request`. Each entry in
`api_fields` has a key (or `other` for names outside
`[A-Za-z][A-Za-z0-9_]{0,39}`), failure kind and shape. String shapes
combine a character class with a length bucket. Unlisted non-string
values have a null shape. A failed `shape` reports `shape_rule` with one of
`not_object`, `depth`, `size`, `key_name`, `leaf_type`, `leaf_text` or
`list_length`. Only a `leaf_text` failure adds `shape_leaf` entries. The diagnostic walk
checks strings up to 32 container levels, 65,536 items per list and 4 MiB of compact JSON.
These limits do not affect admission. Entries include `char:<name>` for each disallowed class
seen (printable ASCII names, `control` or `non_ascii`) and `len:65-128`, `len:129-1024` or
`len:1025+` for leaves over 64 characters. A complete walk counts failing strings with
`leaves:1`, `leaves:2-15`, `leaves:16-128` or `leaves:129+`. A partial walk keeps the classes
seen so far and replaces the count with the first stop reason, `walk:depth`, `walk:list_length`
or `walk:size`.

Each walk reports one compact JSON byte range charged through the stop or completion
(`bytes:0-65536`, `bytes:65537-262144`, `bytes:262145-1048576`, `bytes:1048577-4194304` or
`bytes:4194305+` for a size stop) and one deepest container level, counting the root as 1
(`depth:1-8`, `depth:9-16`, `depth:17-32` or `depth:33+` for a depth stop).
These entries print no value, path, key name or position. Counts total by `shape|shape_leaf|<token>`.
Nested names and values stay private. Pass the flag again with `--counts` for totals
by `key|kind|shape`. Both diagnostic flags can be used together.

Collect one stdout JSON line per invocation from the same installation.
To generate the batch counts, run

```sh
python3 -I -B claude_producer.py --counts < reports.jsonl > counts.json
```

Check exit 0 before using the result. The `histogram` object nests reason,
site and record type in that order. It counts holds and size deferrals,
skips admissions and includes no unit identifiers. Existing batch writers
can add that object to their own counts.
