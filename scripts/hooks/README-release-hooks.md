# Hooks from an unpacked release

After verifying and extracting a P1 release, install the client profile:

```sh
node "$HOME/.golems/current/scripts/hooks/install-hooks.mjs" \
  --host client --source "$HOME/.golems/current" --apply
node "$HOME/.golems/current/scripts/hooks/install-hooks.mjs" \
  --host client --source "$HOME/.golems/current" --status
```

Omit `--apply` for a dry-run. Python 3.11+ and Node are required. The client
installer discovers clones under ~/Gits through Git and creates no worktree. It refuses an existing
owner pin or hooks linked into `.worktrees/hooks-live`. When `scutil` is available,
it also refuses the owner's MBP hostname; other hosts and absent `scutil`
remain supported. It verifies P1's `MANIFEST.json` hashes and modes and, when
present, its hash in `~/.golems/release.json` (`manifest_sha256`). It rejects extra
hook/import files and links Claude hooks and Codex commands to the resolved release directory. Updating the
`current` link requires re-running the hook installer to select the new release.
Use the release updater for updates; `--update`, `--restore-live` and `--manifest`
belong to the owner checkout path and are refused with `--source`.
If a registered shell guard reports an unavailable policy hook, rerun the
release installer and the client hook command above.

The `client` manifest profile installs tmp-block, git-guardian and human-confirm.
Entries with `ownerOnly: true` are skipped with a printed reason. Installation
and status print `private_gate: skipped (client host)`; the hook-specific receipt
is `~/.claude/hooks/golems-hooks-release.json`. The owner's MBP profile and
private regression gate retain their existing behavior without `--source`.

The archive omits pytest suites. Before configuration writes, the shipped
`release-self-check.mjs` runs 12 public allow/deny specimens through the release's
Claude launcher and Codex adapter, then the installer verifies the source again.
These are policy smoke tests; they do not replace the owner's full suites or
native Mac ratchet rows.

Status `drift=0` means release content, links and registrations match. It reports
Codex trust separately and never writes `config.toml` or creates trust. Review
`/hooks` from plain Codex and verify native denial before calling a seat guarded.
The release checks prove a no-token lease is denied by human-confirm. Approved
token authorization still uses the gate's git-bound anchor contract and is not
supported or proven for a release with no checkout.

Only the M1 release client manages Firecrawl. Apply needs Tailscale, Cargo,
and Node 22 or newer with npm on the first install. It installs
`firecrawl-local` 0.1.0 with Cargo's locked dependencies and `firecrawl-mcp`
3.42.0 with the checked-in npm lockfile. Launchd keeps the API on
`127.0.0.1:3912` and the MCP front at `http://127.0.0.1:3913/mcp`. Once
both jobs are ready, Tailscale Serve shares only the front at
`https://<m1-tailnet-name>:3913/mcp`. The installer derives the name from
the node's Tailscale status using an absolute CLI path. An occupied port
with a different mapping or Funnel enabled skips Firecrawl setup and its
Codex migration while hook installation continues. Cloud fallback and
private scrape targets are disabled. Logs are under
`~/Library/Logs/golems/firecrawl/`.

Once both jobs answer their readiness checks, the installer replaces the
legacy Codex stdio entry with the shared MCP URL under
`[mcp_servers.firecrawl]`. It accepts the original `firecrawl` table and the
older `firecrawl-local` spelling. A Firecrawl installation or readiness
failure leaves the MCP entry as-is and hook installation continues.
Status reports each job and the Serve mapping independently and labels the Codex entry
`ok`, `stdio`, `missing`, or `conflict`. The M1 sync config guard uses
Python 3.11 or newer to validate the exact migration. Local Codex uses the
loopback URL when the tailnet is down. T3 registration on both Macs uses
the tailnet URL. The M4 owner profile installs no Firecrawl components.

The owner-host check matches the exact `MacBook-Pro` LocalHostName. Renaming
the MBP would allow the explicit `--migrate-owner-install` flag there; this is an
accepted risk consistent with the owner installer.

The owner `mbp` profile also includes `m1-window-gate`, configured privately in
`~/.golems/m1-window-gate.json`. It is absent from the client profile. No config
allows calls; an open registry window blocks unrelated M1 dispatch. Claude
covers Bash and selected T3 environment calls; Codex covers Bash only. See the
[gate contract](../../skills/golem-powers/m1-window-gate/SKILL.md) for boundaries.

Both owner and client apply runs synchronize a lightweight publication pre-push
across clones under ~/Gits and their shared worktree configuration. Existing
hooks remain in place and are chained through a managed hooks directory. Status
fails on missing or changed wrappers, policy versions or clone configuration.
The opt-in heavy suite remains chained when previously configured.

### Husky pre-push

For `.husky` (v8) or `.husky/_` (v9), use the following as the entire
`.husky/pre-push` file, with LF line endings and a final newline. Mark it
executable with `chmod +x .husky/pre-push` and track the executable bit in Git.

```sh
#!/bin/sh
common=$(command -p git rev-parse --path-format=absolute --git-common-dir) || exit 1
exec "$common/golems-boundary-hooks/pre-push" "$@" --golems-boundary-only
```

The command forwards Git's stdin and destination arguments and returns the
managed guard's exit status directly. The final argument prevents the managed
wrapper from calling a previously recorded Husky hook again after a successful
scan. Husky stays responsible for the other Git hooks.

Status reports `ok husky-chain` when that file and the managed wrappers pass
verification. For v9 it also requires the unmodified generated launcher and
dispatcher from Husky 9.1.3 through 9.1.7. Run status with Husky enabled, without
a Husky user init script or project-local `sh`, `git`, `cat` or `gh` shims.
Every linked worktree using a relative Husky path needs its own matching files.
A worktree can also use the common managed path. A different override requires
explicit reconciliation.

Apply repairs managed wrappers and retains a recognized Husky path. An
unrecognized or incomplete chain reports drift in status. Apply sets the
managed path in that case, subject to the same worktree override checks.

Rollout: the lead runs the existing client install command above on M1 after
merge, recording before/after core.hooksPath inventory and a refused push to a
throwaway local bare remote. The M4 clearance hold is lifted; installations
follow normal release verification.
Local fixtures are not machine rollout evidence.

Older releases without publication-boundary files remain installable: apply
prints a loud sync-skipped warning and status reports
`boundary-prepush drift: release lacks boundary files`. Releases declaring these
files still fail closed on missing or changed content through manifest integrity
checks; their boundary sync errors are not suppressed.

Owner checkout updates (`--host mbp --update --apply`) also fill missing entries
from `skills/catalog.json` using the repoint-skills link-missing function. This
runs in the existing hook-update step before skills receipts, including when
called by post-merge-live. It targets the owner checkout, preserves existing
Codex-to-agents links, and refuses conflicting entries by name before hook writes.
When checkout HEAD differs from the selected hooks-live pin, the update names
both commits and warns that skills link from the checkout. Link failures print
a named refusal; a partially linked update can be retried without overwriting.
Dry-run reports missing links without creating them. Client release installation
continues to use the release installer's link phase.
