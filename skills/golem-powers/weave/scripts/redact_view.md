# Codex projection holds

`redact_view.py` exits 2 on a hold and publishes no view. A projection
failure reports the check in `at`, a closed-list `record_type`, and
`item_type` where applicable. The record label at a final consistency check
describes the last record processed.

## Message mirrors

Each completed message mirror needs its own selected message in the same
turn and role. Exact text matches take priority. An unmatched agent mirror
with one part, no text elements and some non-whitespace text may use a
remaining agent message if the mirror is a strict prefix of its text.
Longer prefixes go first, choosing the shortest match and breaking ties
by input order. The selected message already contains every character,
so the mirror adds no text or event. The view drops accepted prefix mirrors
just like exact mirrors. Each event keeps its source record number in
`native_line`. Every built view's proof includes `accepted_prefix_mirrors`,
even when the count is zero.

Only a failure of this check adds `mirror_mismatches` to the proof.
`total` counts distinct unmatched keys. `entries` describes the first 20 in
first-mirror order. No text, text digest or native identifier is included.

Each entry gives `role` (`owner` or `agent`), `turn_index` (one-based, in
order of first appearance, including turns without projected events),
`excess` (remaining unmatched copies), and `mirror_chars` (character
count after joining parts). `mirror_parts` and `has_text_elements` record the
part count and whether any part has nonempty text elements on the last
unmatched mirror for that key.

The first applicable `category` wins. Ties use selection order.

| Category | Evidence |
| --- | --- |
| `role_swapped` | Same turn and text, opposite role |
| `other_turn` | Same role and text elsewhere. `turn_delta` is message index minus mirror index in turn order |
| `whitespace_only` | Different text in the same turn and role matches after collapsing whitespace and trimming |
| `prefix` | In the same turn and role, either text strictly prefixes the other. Includes `message_chars` |
| `same_turn_other_text` | Other text in the same turn and role. `message_chars` gives the closest length |
| `duplicate_mirror` | An exact match exists with too few copies |
| `no_message_in_turn` | No message of that role in that turn |

## Batch counts

Run `python3 -I -B redact_view.py --counts < proofs.jsonl` with one proof per
line. Check for exit 0. The histogram groups holds by reason and site.
Record or item labels count held proofs as before. Mirror category labels
in the same bucket count reported keys once each, up to 20 per proof,
regardless of excess. Unknown categories are ignored.
