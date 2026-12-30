# Visible attachment reader smoke — 2026-11-29

Source: generated 2s silent MP4, 320x240 blue background with a yellow 100x100 square
at (60,60). One extracted window PNG, no private footage. Planned allowance:
1 sheet x $0.10 = $0.10 including one retry; no API key or paid eval used.

Child: [sc-qa-t3reads synthetic window 01](t3-thread://v2/ccab97e3-1c39-4471-b2f1-ae0e076cec03/thread:delegated-task:command%3Amcp%3Aaaf9e188-2aac-4f02-b9ae-dff4d1747486%3Adelegate-task%3Asc-qa-t3reads-window01-ready).
Pinned/executed model claude-sonnet-5-5 (claude.subagent.cheap), effort high;
fastMode omitted because the live catalog does not offer it for this model.
Created via delegate_task, then upload exact PNG bytes and t3_thread_send_attachments.
Readiness was a separate turn and did not count as a read. Attachment run requested
01:23:48.265 UTC, completed 01:23:52.293 UTC.

Returned: background blue; foreground yellow square left of center (x 60–160,
y 60–160); read 1/1. Provider session JSONL contains one user image block,
zero assistant tool_use blocks; T3 activity contains no tool calls. This proves
one attached-image read, not a full-video QA pass or an empty host tool inventory.
The child received a CodeRabbit sign-in notice and a correction hook prompt;
it used no tools. No claim of hermetic isolation is made.

Read-only tokenlayer.proxy_usage FINAL query, matched by provider session
b6122cc3-1095-4d0d-80a8-74802503de4d and the two run intervals:

| UTC timestamp | Model | Auth type | HTTP | Request ID |
|---|---|---|---|---|
| 2026-11-29 01:23:36.817 | claude-sonnet-5-5 | oauth | 200 | 01a224e6-84ee-79d7-af71-4945bc365129 |
| 2026-11-29 01:23:50.464 | claude-sonnet-5-5 | oauth | 200 | 01a224e6-ba3c-7eff-b2dc-45e10e7e58ac |

Billing route observed: subscription OAuth through the traced hub. No token counts,
keys, account labels or credential values are included. The first row is readiness;
the second is the actual image read. Source T3 exports, admission and current-run
receipt were retained in the private lane evidence folder; reader-policy accepted
the native receipt. Child auto-settled after completion.

Fail-first route check on base 4b320acb: 3 failed; fixed route: 3 passed.
The initial red test accidentally reached the old shell adapter with invalid image
bytes because it lacked a provider trap. It failed, produced no successful read,
and its red output is retained. Pytest later rotated its temporary per-provider receipt before harvest; that original receipt is unavailable. The test now traps provider executables.
This accidental invocation is not the T3 read proof or an authorized shell route.

Prompt-behavior comparative eval: NOT_RUN (brief forbids API-key/paid evals).
This bounded operational smoke and static/runtime regression checks are the proof;
they do not measure accuracy across real recordings or prove instruction isolation.

The provider's attached image bytes match the admitted PNG SHA256:
`a4431a1b24ff1eb622e74f016ce8855d6caeaaaa848864a3d09c3d16a44d0350`.

Historical proof only: the first-review fix replaces this shared-checkout receipt
path with a fresh T3/provider-session check and isolated reader checkout. This
older smoke does not prove those new gates. See the PR's current-head proof for
the isolated rerun and its fresh-source receipt. Receipts now come from T3 state
only (references/t3-image-reader.md step 6); the session-file and hub checks this
record describes are gone.
