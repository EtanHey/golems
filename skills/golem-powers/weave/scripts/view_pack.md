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
  --scratch-dir /private/run/scratch \
  --root /local/scanners --tools core --extra-tools extra --index local/index.json
```

The equivalent Python call is `produce(session, stream, root=..., tools=...,
extra_tools=..., index=..., scratch_dir=...)` with Path arguments. Supply an
existing mode 0700 scratch directory inside the private run tree. The producer
removes its temporary subdirectory after the scan. Both interfaces check the
encoded source and adjacent joined bodies through the reader privacy gate.
Exit 2 or a `Deferred` exception withholds the unit. Keep all inputs and
outputs private and gate the final packed files separately before distribution.

In revision `d1-v1`, rows count projected events. Each carries its one-based
`native_line`, native `channel` and full UTF-8 `size_bytes`. An ordered
message can yield several rows. Event, turn and
call labels are local to the stream and assigned in first-seen order.
Codex echoes require adjacent identical asks from opposite channels in
one native turn. For Claude without explicit turns, a user message with
an ask starts a turn. An explicit pasted block has delivery `pasted`.
Ambiguous user text stays `mixed` and earns no direct owner attribution.
Keep an independent native row and call map to detect omissions before
projection. A self-consistent shorter inventory can pass the codec.

Each call and result carries the tool name in `tool` and its local link
in `call_id`. Ordinary calls require exactly one matching result. A hosted
Codex `web_search_call` is self-contained. It gets a unique call ID, tool
`web_search` and the action query as text, with no synthetic result.

For Codex `event_msg/item_completed`, a `CommandExecution` or `FileChange`
can mirror an earlier exec or apply_patch call in that turn. Each completion
consumes one call with the same tool family and exact request, in any
completion order. A string and an argument list are distinct. For object
arguments use `command` or `cmd` for exec and only `patch` for apply_patch.
Keep the model-facing `function_call_output` or `custom_tool_call_output`
because that is what the agent saw, even when the completion has more output.

An unmatched action emits a call and result on the same native line, linked
internally by `item:<id>`, separate from `call:<id>`. Both receive the same
local call ID. Validate the following fields even on a mirror.

- `command_execution` requires a nonempty command string or argument list.
  Its compact JSON result contains only the string `aggregated_output` and
  integer `exit_code`.
- `file_change` requires a nonempty `changes` object or list. Its compact JSON
  result contains the strings `stdout`, `stderr`, `status` and any `exit_code`.

The successful CLI receipt includes a `zero_rows` histogram of all omitted
records by type, including exclusions. Pass an empty dictionary as
`zero_rows=` for the histogram or `receipt=` for all accounting fields in
Python. These fields stay outside the stream.

- In `record_balance`, `total = emitted + zero_rows + excluded`. Count each
  native record once. A split message or call/result pair counts as one
  emitted record. Here `zero_rows` counts only metadata and verified mirrors,
  plus Claude omissions. `excluded` counts Codex reasoning and harness records.
- `excluded_reasoning` counts reasoning records. `excluded_reasoning_text`
  counts the subset of response reasoning items carrying a summary, content
  or text. Neither summaries nor raw reasoning enter the stream.
- `excluded_harness` counts each developer or system message, tool inventory
  or world state once. For settings it counts each `cwd`, each
  `developer_instructions` string and each workspace root separately.
  A usage record can contribute zero fields. These field counts are separate
  from the native record balance.

Only these native records or blocks may yield zero rows after span checks.

| Provider | Allowed omission | Reason |
| --- | --- | --- |
| Codex | `session_meta`, `turn_context` | Supply session identity and turn context. |
| Codex | `event_msg/task_started`, `task_complete`, `token_count` | Turn lifecycle and counters. A task start sets the current turn. |
| Codex | `response_item/message` with role `developer` or `system` | Harness instructions. |
| Codex | `response_item/reasoning`, completed `Reasoning`, `event_msg/agent_reasoning` and `agent_reasoning_raw_content` | Counted reasoning exclusions, even when only one representation occurs. |
| Codex | Completed `UserMessage` or `AgentMessage` | At end of unit each needs one byte-identical row with the same turn and role. Either may come first. |
| Codex | Completed `CommandExecution` or `FileChange` | Verified one-to-one action mirror as described above. |
| Codex | `event_msg/thread_settings_applied`, `event_msg/token_usage_record`, top-level `token_usage_record` | Validate nested settings and usage strings against known keys and restricted values. Workspace roots must be absolute paths. |
| Codex | `response_item/additional_tools`, `response_item/world_state`, top-level `world_state` | Reject a user role or any `call_id`, `message` or `text` field in the payload. Top-level variants require an untyped payload. |
| Codex | `event_msg` with `exec_command_begin`, `exec_command_end`, `patch_apply_begin`, `patch_apply_end`, `mcp_tool_call_begin`, `mcp_tool_call_end`, `web_search_begin`, `web_search_end` | Require a call ID already declared by a response item of the matching tool family. |
| Claude | `summary`, `file-history-snapshot` | Session label and file history metadata. |
| Claude | Non-error `system` records except `compact_boundary` | System notices. Errors project as outcomes and compaction stops the unit. |
| Claude | Signed assistant `thinking` block with empty thinking | Signature only. Count the record only when no other block emits a row. |

Unknown records stop the entire unit, even on the last native line.
For a plain `.jsonl` inventory copy without a decoded digest, the discovery
comparison checks size and mtime only. A same-size edit that preserves mtime
can go undetected. The decoder also checks for changes during the read.
Selected manifest archives require a matching decoded SHA-256.

## Differences from the interim producer

- The interim path handles Codex. This producer also handles Claude. At least
  one Claude record must carry a session ID and every supplied ID must match
  the selected unit, including any sidechain identity. A queued attachment
  prompt becomes a mixed ask. A compact boundary or machine summary defers
  the unit before any summary can become an ask.
- R3b stops on `web_search_call`. This producer keeps the query as a call
  so readers can see the search. R3b also stops on tool lifecycle notices.
  This producer accepts verified notifications and rejects orphan notices.
- A marked `pasted: true` block gets its own row. Unmarked Codex text blocks
  stay together. A turn ID that returns after another turn defers the unit.
- Structured tool arguments and results use compact JSON in `text` to retain
  all fields, including Claude result lists. `size_bytes` measures this JSON.
  The interim condenser could flatten a list or retain only a text field.
- Tool rejections and `approval_denied` or `permission_denied` outputs remain
  result rows, matching interim approval handling. Only content refusals stop
  projection. A redaction flag has its own reason.
- Both paths retain an `event_msg` agent message and its corresponding
  assistant response as separate outcomes. Only asks can be marked as echoes.
  Check the channels before counting these outcomes as distinct answers.
  The distinct `item_completed` message format uses the mirror rule above.

The producer reports the following reasons without source text or paths.

| Reason | Meaning | Interim name where applicable |
| --- | --- | --- |
| `invalid_source` | Invalid selection, copy, decoded data or stream structure. | `scope`, `invalid_or_changed` |
| `identity` | Missing, invalid or mismatched native identity, or repeated Codex session metadata. | `identity` |
| `unprojected_record` | No projection or allowed omission for this record. | `unsupported_record` |
| `unmatched_mirror` | A completed user or agent message lacks a matching occurrence in its turn. | `unmatched_mirror`, `unsupported_record` |
| `incomplete_span` | Truncation, compaction or an incomplete or unsupported message block. | `refused_span`, `unsupported_block` |
| `refused_span` | Content refusal block, refusal flag or refusal stop reason. | `refused_span` |
| `redaction_required` | Redacted content, failed scan or mismatched scan receipt. | `refused_span`, `redaction_required`, `scanner_binding`, `gate_binding` |
| `gate_unavailable` | Missing scanner or missing or invalid local index. | — |
| `invalid_scratch` | Missing scratch directory, symlink, non-directory or mode other than 0700. | — |
| `media` | Unsupported media or embedded image or audio data. | `media` |
| `unsupported_event` | Codex error, abort or cancellation event outside the view contract. | `unsupported_event` |
| `unknown_turn` | A projected event lacks a usable turn ID. | `unknown_turn` |
| `noncontiguous_turn` | A previous turn resumes after a different turn. | — |
| `invalid_link` | Missing, duplicate, orphaned or mismatched link or tool. | `link`, `duplicate`, `orphan`, `tool_identity`, `unsupported_record` |
| `open_call` | Missing tool return or unfinished hosted search. | `open_call` |
| `empty_stream` | No events remain after allowed omissions. | `identity` |
| `invalid_input_or_output` | CLI could not read the selection or create the private output. | `write` |
| `record_balance` | Native records do not reconcile with emissions and omissions. | `record_balance` |
