# Recover a digest when the ingest process dies

**Proposed repair.** The regression test runs against the unchanged CLI. Both store
paths dispatch the same digest twice if the CLI dies while its store is still
working. Neither the test nor this design establishes how a live store handles
two requests.

## What fails

In `scripts/stalker/stalker-brainlayer.sh`, `build_brain_payloads` opens the run
directory on fd 9. The payload builder locks that open file description with
`flock`. The shell keeps it across the receipt check and the final status write.
In `brain-delivery/runs.sh`, the subshell closes fd 9 **before** `store_payloads`.
That prevents an unrelated descendant from holding the run busy indefinitely.

The CLI can now die while that subshell is waiting for a custom command or a
batch call. The last lock reference disappears. In both branches of
`brain-delivery/store.sh` the ID is recorded only after the call returns.
A second ingest can therefore read an empty slot and call the store again.
The first writer can still publish its own receipt afterwards.

## Invariants

- At most one unresolved attempt for a run and digest version. Use the existing
  `human-digest:<sha256>` record key from the captured payload. A different
  digest cannot be satisfied by an old ID. Keep the current handling of other
  records, including versioned curated gems and legacy receipts.
- Keep exclusion continuous from the locked read to durable publication. Neither
  a store nor its detached descendants may hold the lock. A busy retry with a
  zero wait budget must return promptly without sending, queueing or marking done.
- Only a matching, validated ID can confirm delivery. A new process must be
  able to recover that ID, rebuild status and mark the stage complete without a
  second dispatch. A queue entry, a zero exit code or the absence of a writer
  cannot confirm delivery.

## Proposed ownership and recovery

1. Keep the CLI's directory lock through final status and queue accounting. While
   it is held, pass a reference to the **same** locked description to a small
   trusted receipt writer. Start this writer before any store can run. Keep it
   alive through acknowledgement and durable recording even if the CLI dies.
   Close each owner's reference on exit. An explicit unlock on either shared
   reference would also unlock the other. Never release and reacquire at handoff.
2. The writer starts the adapters with all lock descriptors closed, including
   saved shell duplicates. Keep the lock out of the configured Python interpreter
   as well as the custom command. A child that loads backend code must already be
   isolated when it starts. Keep a single batch connection. Send one record at
   a time and return its result to the writer over a private channel. The writer
   alone publishes receipts. It can finish the current record even if the CLI's
   output reader disappears. Bound the wait and treat lost replies as uncertain.
3. Under that lock, durably record the run, digest key and unique attempt ID
   **before** exposing the digest to either adapter. Use a per-run journal with
   atomic replacement in the same directory, file sync and directory sync.
   If publication fails, stop before sending. Preserve the intent if any later
   step fails. An adapter must have no way to send an unjournaled digest, even
   if its process survives the writer.
4. Validate the reply against the current attempt and the existing ID rules.
   Persist the ID in the journal first. Project it once to the existing
   `.brainlayer-store-state.jsonl` format under lock. Preserve prior rows, make
   the update durable, then clear the journal durably. The batch append already
   calls `fsync`. The custom append currently only closes its file. A partial
   write must leave recoverable evidence. Never let a stale response overwrite
   a newer attempt or silently choose between conflicting IDs.
5. Both `ingest-run` and `queue-run` must resolve this state under the same lock
   before selecting work. This includes the timeout fallback in `post-stream.sh`.
   Derive counts and the stage marker from confirmed, current records. A later
   caller can finish this accounting when the original CLI died. Keep the
   digest verifier's requirement for a matching stored row with a nonblank ID.

| Evidence on restart | Safe action |
| --- | --- |
| Failure before the adapter could receive this digest, e.g. startup failed before handoff | Leave the ordinary retry or queue path available. |
| Writer still holds the lock | Wait within the existing budget or report busy. Leave local state alone. |
| Durable intent without an ID | The call might never have started or might already have committed. Keep the attempt unresolved. Block automatic resend, ordinary replay and completion. |
| Adapter acceptance observed, reply lost | Dispatch is proven. Commitment is still unknown. Reconcile as above. |
| Validated ID durable in the journal | Finish the local receipt if missing. Reuse a matching row after a crash between receipt and journal cleanup. |
| Conflicting IDs, unreadable intent or incomplete evidence | Retain the evidence and report an explicit reconciliation error. Do not infer success or start over. |

Resolve uncertainty through an authoritative lookup by stable run and version,
or a backend contract that atomically deduplicates that key and returns the
original ID. A negative lookup permits a new write only after the prior attempt
can no longer commit. Otherwise hold for explicit reconciliation. No such
backend capability is assumed here. A lost reply and a crash just before
dispatch can leave identical local evidence. A local lock cannot promise both
automatic progress and exactly one external write in that case.

Preserve ordinary startup failure, partial retry and queue behavior for known
failures. For ambiguous digest outcomes keep the payload and diagnostic
available separately from automatically replayable work. A command that exits
without a usable ID cannot be assumed to have done nothing. Account for this
distinction in the queue and command-boundary fixtures before changing any
public contract. Preserve their existing assertions.

## Alternatives

- Giving the store fd 9 directly can pin the lock in a detached process.
- A signal trap, a PID check or a delay cannot close the gap after a hard kill.
- Recording success before dispatch can lose the digest. A bare pending flag
  without the original ID or a reconciliation path can strand it indefinitely.
- Backend idempotency would protect the external effect, but by itself it still
  allows the duplicate dispatch reproduced here.

## Reproduction and acceptance

Run `python3 -I -S -B scripts/tests/test_stalker_delivery_interruption.py -v`
from the checkout, using the applicable test lock. The test supplies its own
home, scratch directory, Python package and command. A FIFO holds the first
digest call before it returns its ID. The fake logs and syncs each entry to the
store. The test kills only the CLI in the two interruption cases and finishes
a zero-budget retry before opening the gate. Two otherwise identical controls
leave the CLI alive. A detached descendant stays alive through a fresh ingest.
Its final handshake checks that the recovery ran while it was still present.

On the broken code the two interrupted cases observe both `first` and `retry`
before release. The retry reports success early. After release the receipts
contain `chunk-retry` and `chunk-first`. The two live controls pass. Require all
four to pass after repair, with one dispatch, exactly one original ID, four
stored records, zero queued, a completed stage and no replay file.

For the repair also force writer death before handoff, after possible acceptance,
after ID persistence and after receipt publication. Exercise both retry commands,
a changed digest, a malformed reply, a late result and a busy timeout. Retain the
existing live contention, descendant, partial batch and contract tests. The
current test covers process death with a surviving writer. It does not simulate
power loss, prove storage-device durability or contact a live service.
