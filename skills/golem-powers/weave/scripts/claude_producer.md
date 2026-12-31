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
| `domain`, `cwd` | Census domain and pinned absolute working directory |
| `folders` (optional) | Set to `"any"` to allow multiple working directories in this unit |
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

By default, every dated record that supplies a `cwd` must name the pinned
directory. With `"folders": "any"`, other absolute paths are allowed,
but at least one reported directory must match the pin or the unit holds
with `other_cwd`. Non-string values, relative paths, control characters and
`..` components still hold. Missing fields contribute no observations.
In both modes, the pin and the records are compared after a text-only cleanup:
repeated, leading and trailing slashes and `.` components do not make another
directory, so `//sample/./` is `/sample`. The refusals see the original text.
The disk is never read, so a link and its target are two directories, as are
names that differ in case or Unicode form. A refused pin holds with `scope`.
If no record reports a directory, the folder check passes in either mode.
All other selection and screening checks still apply.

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
`is_subagent`, `cwd`) and an optional `shapeHash` and `version`. Hashes must be
16–128 lowercase hex digits or a `sha256:` prefix followed by 64 lowercase hex
digits. The version has one to three numeric parts and an optional suffix. It
must fully match
`[0-9]{1,6}(?:\.[0-9]{1,6}){0,2}(?:[-+][0-9A-Za-z.]{1,24})?`.

Only `api-request-shape` allows `shape`, an object. Only `api-request` allows
these fields, all optional:

| Field | Rule |
| --- | --- |
| `requestDigest` | A hash as above |
| `querySource` | String matching `[A-Za-z][A-Za-z0-9_:-]{0,63}` |
| `id`, `base` | String matching `[A-Za-z0-9_-]{16,128}` |
| `keep` | Integer. A boolean or float holds |
| `echoWireToolInputs` | Boolean. 0 and 1 hold |
| `cacheControl`, `tail` | List, walked |
| `params`, `thread` | Object, walked |

The selector skips both bodies, so the producer walks all of `shape` and of
the four walked fields. Free text cannot ride along in a nested field unseen.
The skip writes nothing from the record, so the check is not what keeps the
text private. It does two jobs: an unknown format fails closed, and text the
reader would lose by the skip must already be in the unit's view.

- Keys fully match `[A-Za-z_][A-Za-z0-9_.:-]{0,63}`. Inside `shape` only, the
  exact key `$schema` is also allowed. Leaves are integers, finite floats,
  booleans, null or strings.
- The walk stops and holds at the first object or list nested deeper than 32
  levels including the field's root, the first list over 4,096 items, or once
  the compact JSON charged so far (ASCII escapes, as `json.dumps` writes it)
  passes 1,048,576 bytes.
- Key names and structure strings get no coverage check. Raising the overall
  limit alone would allow more unchecked text. Each record therefore
  has a separate 65,536-byte UTF-8 budget for their combined contents.
  Each occurrence counts, including repeats. Exceeding it holds with `size`.
  Free text, numbers, booleans and null consume only the overall byte budget.
- Both byte budgets belong to the record. Its walked fields share them, in
  field name order, so two fields that each fit can hold together.
- A string matching `[A-Za-z0-9_.:/+-]{0,64}` in full is structure. Any other
  string is free text. The producer keeps the distinct free-text strings in
  memory until the unit ends and never writes, hashes or reports them.

Any extra field or invalid value holds the unit with `unsupported_record`.

After the last record, every free-text string must appear, as a substring,
in text a projected record carries: an event body (user text, assistant text
or a tool result) or any string inside a tool call's arguments, which the view shows
JSON-encoded. Thinking never counts: the projection excludes it, so a reader
never sees it. On a thinking block, the producer checks for a nonempty
`refusal` first and holds the unit with `refused_span` if it finds one.
Otherwise, a `text` or `refusal` key holds the unit with
`unsupported_block`. Text from skipped rows does not count. A record later in the
unit can cover a skipped record that came before it. Any string not found holds
the whole unit with `uncovered_text` at the `covered` site. The record type is
`api-request-shape` if any `shape` text is uncovered, otherwise `api-request`.

## Outputs

With `"folders": "any"`, private `checks.json` contains real folder paths.
`folder_rows` counts dated records per reported directory, including skipped
rows. `moves` lists changes in order with the source line and both paths.
Both hold the cleaned-up path, not the spelling in the record.
The scanners do not screen this file. Never copy it to readers.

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
values have a null shape. `not_int` and `not_bool` report the JSON type found.
A failed walked field, `shape` included, reports `shape_rule` with one of
`not_object`, `not_list`, `key_name`, `leaf_type`, `depth`, `list_length` or `size`.

An `uncovered_text` hold reports, for each walked field with uncovered text,
`shape_rule` `uncovered_text` and `shape_leaf` entries for that field's distinct
uncovered strings across the unit: `char:<name>` for each
disallowed class seen (printable ASCII names, `control` or `non_ascii`), `len:65-128`,
`len:129-1024` or `len:1025+` for strings over 64 characters, and one count,
`leaves:1`, `leaves:2-15`, `leaves:16-128` or `leaves:129+`. `--counts` accepts
`shape_leaf` and `uncovered_text` only from that site, and refuses an `uncovered_text`
hold at any other site or any other reason at that site, with or without
`--name-api-fields`. These entries print no value,
path, nested key name or position. Counts total by `<field>|shape_leaf|<token>`.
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
