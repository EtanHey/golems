# Lossless event views

Use one **already sanitized, complete** JSON stream per view, before any clipping,
deduplication or reclassification. Keep the original outside the view as the trusted
reference for verification. This tool does no sanitization or session discovery.

From this directory, with a fresh output path, try the following synthetic stream.

```sh
cat > example.json <<'JSON'
{"stream":"example","revision":"v1","first":10,"last":12,"last_complete":"c",
 "events":[
   {"row":10,"id":"a","kind":"ask","text":"Repeat"},
   {"row":11,"id":"b","kind":"echo","echo_of":"a","text":"Repeat"},
   {"row":12,"id":"c","kind":"ask","text":"Repeat"}]}
JSON
python3 view_pack.py pack example.json example-view --part-bytes 4
python3 view_pack.py verify example.json example-view > restored.json
```

Rows are contiguous nonnegative integers with inclusive bounds. The final event ID
must equal `last_complete`. Supply stable, nonempty string IDs, stream label and
revision. Each event has UTF-8 text and one of eight case-sensitive kinds.

| Kind | Link rules |
| --- | --- |
| `call` | Declare a unique `call_id`. |
| `result` | Reference an earlier call by `call_id`. Each call accepts at most one result. |
| `echo` | Name an earlier identical ask via `echo_of`. |
| `ask`, `refusal`, `correction`, `revision`, `outcome` | Neither link field is allowed. |

Only the indicated kinds accept each link field. All occurrences keep their positions.
All additional event fields survive, including decision fields, timestamps and turn
IDs. A declared `size_bytes` must match the full text and `truncated` must be false. Compaction markers are rejected.

In `view.json`, each `rows` entry is `[row,id,kind,other_fields,body_index]` in
source order. Each body is `[prefix_index,parts]`. Both indices are zero-based.
Equal texts share a body. Equal first chunks share a prefix. The default chunk
limit is 4000 bytes, minimum 4. Splits respect UTF-8 character boundaries.
After the inline prefix, each part links to `<slot>.txt` with a contiguous
half-open byte range and SHA-256. Slots are unique within a view. Gate all files
before distribution and assign each slot to a reader. A file receipt alone
does not certify review, context fit, or completion by a reader.

Pack requires a new directory and returns `output exists` if the path is taken.
It creates files with mode 0600 and publishes `view.json` only after checking
the written manifest and payloads. Failed runs may leave partial files.
Verify independently reconstructs against the retained
stream and emits JSON only on success. Compare decoded JSON, since formatting
and object key order may change. A nonzero exit invalidates the entire output.
An already shortened source with consistently rewritten bounds cannot be
detected without an independent original. Scheduling, cross-turn segmentation
and publication are outside this single-stream codec.

## Producing a source from one inventory entry

Give `view_source.py` a private JSON object containing one single-copy domain
unit or one selected session from the corpus manifest. Use an opaque stream
label, a fresh output file and trusted local scanner directories.

```sh
python3 view_source.py selected.json source.json --stream example \
  --root /local/scanners --tools core --extra-tools extra --index local/index.json
```

The equivalent Python call is `produce(session, stream, root=..., tools=...,
extra_tools=..., index=...)` with Path arguments. Both interfaces check the
encoded source and adjacent joined bodies through the reader privacy gate.
Exit 2 or a `Deferred` exception withholds the unit. Keep all inputs and
outputs private and gate the final packed files separately before distribution.

In revision `d1-v1`, rows count projected events. Each carries its one-based
`native_line`, native `channel` and full UTF-8 `size_bytes`. Metadata lines
can yield no rows. An ordered message can yield several. Event, turn and
call labels are local to the stream and assigned in first-seen order.
Codex echoes require adjacent identical asks from opposite channels in
one native turn. For Claude without explicit turns, a user message with
an ask starts a turn. An explicit pasted block has delivery `pasted`.
Ambiguous user text stays `mixed` and earns no direct owner attribution.
Keep an independent native row and call map to detect omissions before
projection. A self-consistent shorter inventory can pass the codec.
