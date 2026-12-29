# Stalker brain delivery

`stalker-brainlayer.sh` remains the public entry for `ingest-run`,
`queue-run`, `reconcile-digest`, and `digest`. It sources `store.sh`, `runs.sh`, and `digest.sh`
from its own directory. The Python payload and digest renderers run as
`python3 - ... < file` so the caller's argument order, stdin EOF, and
shell-facing command boundary match the original heredocs.

`payloads.py` builds ordered BrainLayer records. `store.sh` handles durable
record keys and retry state; `runs.sh` sequences ingest and queue operations.
`digest-data.py` reads and aggregates runs, and `digest-render.py` formats the
digest within the existing body limits. The digest renderer loads its
data module by the entry's real path, with a path-specific cache key. It does
not add to `sys.path`; separate installed copies keep distinct module and
class identities. The shell sets the internal `STALKER_DIGEST_DATA_PATH` only
for the renderer subprocess because a Python script read from stdin has no
useful `__file__` path. Direct execution of
`digest-render.py` uses its adjacent data file. Loading the data module
temporarily disables bytecode writes so digest calls do not create a checkout
`__pycache__` directory.

The data module is loaded when `main` runs, not when the renderer is imported.
Digest failures use native tracebacks. Frame locations are diagnostic, while
the final exception line, exit, digest title/body and artifacts are
checked against the untouched base.

`scripts/tests/brain-delivery-contract.py` compares stdout, stderr, exit
status, command boundaries, and all final emitted files with untouched-base
goldens. `test-brain-delivery-isolation.py` checks two simultaneous copies.

The digest subcommand always prints its existing title/body to stdout and returns
the renderer status. It sends no message. `--dry-run` remains accepted; BrainLayer
dry-run aliases affect ingestion only.

Stores select the BrainLayer source environment's `.venv/bin/python` when present.
`STALKER_BRAINLAYER_PYTHON` explicitly overrides it. A custom
`STALKER_BRAIN_STORE_CMD` must return one plain chunk-ID token on stdout.
Ordinary records without an ID stay queued. A failure to launch the store
or open the batch connection leaves every pending record eligible for replay.
If saving the initial attempt fails before dispatch, the writer removes
the unsent attempt so the next ingest can proceed. If the lock is busy,
retry the same command once the active ingest finishes.

The human digest is keyed by the SHA-256 of the captured `digest.md` bytes.
For a pending digest, `digest_writer.py` shares the CLI's run lock and sends
one record at a time. Neither the custom executable nor the configured
interpreter inherits the lock. The batch adapter uses one connection.
Before sending the digest, the writer saves its payload and attempt in
`.brainlayer-digest-<hash>.json`. It saves the acknowledged ID there before
publishing the stored row. Both ingest and queue can finish that publication
after an interruption.

Once the store could have accepted a digest, a lost or malformed response
leaves delivery `unresolved` (exit 75). Neither command sends or queues that
version again. Check BrainLayer or the configured store for the run and
`record:human-digest:<hash>` tag printed by the retry. Use the command in
that message with the original attempt identifier.

- If it arrived, use `reconcile-digest <stream-dir> <attempt> --stored ID`
  with the verified chunk ID to finish the receipt without sending again.
- Only after ruling out both a committed write and a late commit, use
  `reconcile-digest <stream-dir> <attempt> --resend` to retry delivery.

Two more states are held, with the reason and a working command in the message:
receipts that name two IDs or none, and a saved attempt that cannot be read or does not
match the receipt. Look in the store, then pass the ID to keep with `--stored`,
or `--resend` if none is there. The other IDs stay on file as `superseded`.
A run that was already marked done keeps its mark while its digest is held,
until the next command really has something to send.

Each decision applies only to the run, digest and evidence it was printed for.
An old command cannot release a later hold. If the outcome remains unknown,
leave the hold in place. Other records and other runs still proceed.
Process exit and historical replay rows cannot establish delivery.

The scheduled morning run goes on past a held run. It fails once at the end,
and `LAST-RUN.json` lists each held run with its short digest hash and the
printed instruction under `held`.

`STALKER_BRAINLAYER_INGEST_TIMEOUT` defaults to `15m`. A standalone store
shares one budget across all pending records, including time already spent
preparing them. Completion and queue fallback each bound the whole contract
invocation, including overrides. A timeout returns 124 from the timed command.
The post-stream verifier retains the final decision. Existing supervisors
keep the store in their process group so cancellation reaches its children.

Dashboard HTML, card media, spike/quiet frames, and gem clips/annotations are
opt-in with `STALKER_DASHBOARD_ENABLED=1`; the default keeps digest text, gems,
transcripts, BrainLayer delivery, and disk-safe archival/retention. A digest-only
completion is `digest-ready` until its current digest hash has a stored chunk ID;
the post-stream verifier fails retryably while that confirmation is missing.
