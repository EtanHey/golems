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
and Node 22.18.0 or newer with npm on the first install. It installs
`firecrawl-local` 0.1.0 with Cargo's locked dependencies and `firecrawl-mcp`
3.47.0 with the checked-in npm lockfile. Launchd keeps the API on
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
After hook publication, either local listener failing its readiness check
makes the install exit nonzero. The hooks remain installed. A Serve-only
problem still prints a warning.

The third launch agent, `com.golems.firecrawl-watch`, checks both local
listeners every five minutes. It waits 30 seconds after a miss and loads
only a repeatedly failing service whose label launchd explicitly reports
missing. It uses the installed plist unchanged. A shared SQLite write lock
on `switch.db` excludes the watcher during switches and releases on exit.
Down and recovery messages go through the disk keeper's inbox route.
Undelivered messages stay queued for the next run. The watcher is normally
idle between checks. Without a relay it logs one warning on the first
queued alarm and continues recovery. It inherits the launch agent's SSH
socket and runs at background priority. A 130-second limit bounds the
whole run, below the installer's 150-second lock wait.

To remove the watcher, boot out `gui/$(id -u)/com.golems.firecrawl-watch`
with launchctl and remove just `~/Library/LaunchAgents/com.golems.firecrawl-watch.plist`.
A later managed hook install will add it again.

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

### Tracked `.githooks` without `core.hooksPath`

A clone can track `.githooks/pre-push` (golems, brainlayer, voicelayer do) yet
never have run `git config core.hooksPath .githooks`. Apply used to record that
clone's custody as `{"original":null}` and chain to `<git-common-dir>/hooks`,
so pushes ran only the boundary guard and skipped the repository's own suite
(the M1 golems clone, 2026-12-17).

A repository opts in by enrolment: one `owner/repo` line in
`scripts/hooks/githooks-enrolled.txt` (today only `EtanHey/golems`). A clone
counts as enrolled only when the raw `remote.origin.url` in its own Git config
file names that repository on github.com, in https
(`https://github.com/<owner>/<repo>[.git]`) or ssh
(`git@github.com:<owner>/<repo>[.git]`, `ssh://git@github.com/<owner>/<repo>`)
form. Includes and `insteadOf` rewrites are not expanded; any other origin, or
none, is not enrolled, and that clone keeps the earlier behaviour: a `null`
record stays `null` and chains to `<git-common-dir>/hooks`.

For an enrolled clone whose custody record is missing or reads `null`, whose
`core.hooksPath` is unset or already the managed directory, and whose main
worktree `HEAD` tracks `.githooks/pre-push`, apply records
`{"original":".githooks"}` and chains every hook to the relative `.githooks`
folder, the repository's documented `core.hooksPath .githooks` setup. The
decision is made once per Git common dir from the main worktree's `HEAD`;
linked worktrees, their names and their checkouts never change it. The report
line reads `clone=<repo> custody=.githooks repaired` (status:
`... custody=.githooks drift`) until the record carries it; later runs are
unchanged.

Adoption never silences a default hook. If `<git-common-dir>/hooks/<event>`
exists as a file for any event the managed wrappers cover (`.sample` files do
not count), apply keeps the record `null`, keeps chaining to those default
hooks and prints `boundary-prepush CONFLICT clone=<repo> tracked=.githooks
default-hooks=<events>: kept the default hooks`, naming the events but never
the hook contents. A CONFLICT is not drift. To adopt, move those hooks into
`.githooks` or remove them, then re-run apply.

An explicit recorded path and a third-party `core.hooksPath` keep their
behaviour. Husky folders are not adopted: their scripts run through Husky's
generated runner, which its own `prepare` step installs. Ratchet row
`boundary-custody-tracked-githooks` replays both shapes on real pushes and
checks each final custody record as well as the tracked hook's marker.

### Custom Git hooks, including Husky

When a clone sets a custom `core.hooksPath`, apply preserves that path and
registers two hooks in the clone's local Git config:

| Name | Event | Managed wrapper |
| --- | --- | --- |
| `golems-boundary` | `pre-push` | `<git-common-dir>/golems-boundary-hooks/pre-push` |
| `golems-identity` | `pre-commit` | `<git-common-dir>/golems-boundary-hooks/pre-commit` |

Git runs the config hooks and the clone's existing hooks independently. The
registered commands use absolute paths in the common Git directory. They
survive branch changes, worktree changes and Husky's path rewrites, and run
when `HUSKY=0`. Husky projects can keep their own pre-push and pre-commit
scripts. Clones without a custom hooks path continue to use the managed
directory and its existing hook chain.

Run `git hook list --show-scope pre-push` and
`git hook list --show-scope pre-commit` to inspect the registration. Status
reports `ok config-hooks` only when both enabled local hooks use the managed
commands in each active worktree and the wrapper files and pinned Node check
pass. A conflicting worktree hooks path still requires explicit reconciliation.

Custom hooks require [Git 2.54 or newer](https://git-scm.com/docs/git-hook/2.54.0).
Running the installer with older Git fails apply for custom paths. GUI clients that lack config-hook
support skip these registrations. Use a Git client that runs config hooks for
guarded pushes and commits.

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
