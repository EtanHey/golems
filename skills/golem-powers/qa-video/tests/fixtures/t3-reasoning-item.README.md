# Synthetic MCP reasoning record

This public-safe record uses the field names and value types observed by a
read-only `t3_thread_read(view: "activity")` call on 2026-11-30. All identities,
text and timestamps here are invented; no private recording content is retained.

`test_t3_activity_export.py` inserts it into a proven synthetic image-read flow.
Before the parser fix, the new file produced 12 failures (including rejection
of `reasoning` and inability to consume MCP page arrays). After the fix, the
T3 receipt/regression suite passed 60 tests. These are local synthetic proofs,
not a successful rerun of the private M4 finalize gate or live billing proof.

Review round 1 found the initial unknown-type skip was too permissive. The
corrected policy skips only reasoning/system_notice and refuses unknown types.
The added execution/unknown-type and export-thread binding tests failed before
that correction with 10 failures (DID NOT RAISE ValueError), 16 passes. Required
message and paging negatives now assert their intended error text.
