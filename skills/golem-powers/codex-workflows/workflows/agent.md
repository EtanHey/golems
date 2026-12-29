# Agent Workflow

Use `agent` for one headless worker when T3 dispatch is unavailable or when a headless
run is explicitly requested. For a normal reachable single worker, use a T3 child.

## Launch

The brief must be an absolute path. Choose exactly one manifest target:

Non-executable template; replace `<task-approved-effort>` only after the parser
check below:

```text
skills/golem-powers/codex-workflows/scripts/codex-workflows.sh agent \
  --repo $HOME/Gits/example \
  --name worker-a \
  --brief /absolute/path/worker-a-brief.md \
  --lead lead-name \
  --run-id example-r1 \
  --effort <task-approved-effort>
```

This legacy entrypoint currently accepts only `--effort xhigh` or `max`;
examples must not pass `low`, `medium` or `high`. Resolve the task-approved effort
against the current parser before launching. If unsupported, report the adapter
mismatch to the lead and use only a separately authorized route. Never silently
escalate effort to make the command run. Effort remains a per-dispatch choice;
the launcher's default is not authorization to raise it.

`--run-id ID` maps to `<run-dir>/<ID>/manifest.json`. Use `--manifest
/absolute/run/manifest.json` instead to create or append to that explicit run;
the repository, run, and lead identities must match.

The harness sends this pointer prompt:

```text
Read and follow /absolute/path/worker-a-brief.md. End with TASK_DONE on its own line.
```

The repository common Git directory and the brief directory are passed through
`--add-dir`; add writable report destinations with repeated `--report-dir`.

## Watch and Harvest

```bash
skills/golem-powers/codex-workflows/scripts/codex-workflows.sh watch \
  --run-id example-r1 \
  --watch-timeout 3600

skills/golem-powers/codex-workflows/scripts/codex-workflows.sh harvest \
  --run-id example-r1
```

`watch`, `status`, `harvest`, and `cleanup` accept either `--run-id` plus an
optional `--run-dir`, or an explicit `--manifest`. With `--run-id`, harvest
defaults to `<run-dir>/<run-id>/harvest`; pass `--output-dir` to choose another
durable destination.

Declare expected worker outputs with repeated worktree-relative `--artifact`
patterns. Absolute paths, `..`, symlinks, and resolved escapes are rejected.
Harvest searches gitignored paths inside the worktree too. An artifact path is
not a shared-repository destination: harvest copies it to
`<output-dir>/<worker>/artifacts/<worktree-relative-path>`.

## Cleanup

The current cleanup engine does not archive ignored personal artifacts. Hold the lane
until the dispatching lead inventories, copies outside it and verifies all ignored
`docs.local/` and personal artifacts, preserves local history, and explicitly authorizes
retirement. Accepted harvest alone does not satisfy this requirement. The command below
is an interface reference for use only after those preservation checks; nightly GC
excludes these nested lanes. Cleanup also refuses live/unharvested workers, and branch
deletion refuses unmerged work unless the caller explicitly opts into the force policy:

```bash
skills/golem-powers/codex-workflows/scripts/codex-workflows.sh cleanup \
  --manifest /absolute/run/manifest.json \
  --worker worker-a \
  --delete-branches
```

Omit the model to resolve `codex.implement`; pass an explicit model only with a written reason.
