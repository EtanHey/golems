# Pinned design skills

Status: upstream bytes copied without edits; usage policy is a separate DRAFT.

| Owner | Source | Pinned commit | License |
| --- | --- | --- | --- |
| Anthropic | https://github.com/anthropics/claude-plugins-official | c9308d8f85c0dd11919e9c9620743e5246980241 | Apache-2.0, frontend-design/LICENSE.txt |
| Emil Kowalski | https://github.com/emilkowalski/skills | 82d613b20ae1ef6e8c1951232d8f8edabf784f95 | MIT, LICENSE in each skill |

Only the five named Emil skills are included. `animate` references `pick-ui-library`,
which is not installed: use existing repo dependencies and never fetch it. Several vendored
files also say "follow `../choreograph/SKILL.md`": `choreograph` is not installed either, so
skip that step and never fetch it. No selected folder has scripts.
Read all SKILL.md, recipes, references and licenses before refreshing. UI code examples
are inert at installation. External URLs (easing.dev, easings.co, author/library sites)
are references, not install-time fetches. `improve-animations` is audit mode only;
its execute mode is **never** used in the fleet. Write plans under
`docs.local/animation-plans/` and send them to the lead for routing. Use quick or
standard, with at most two authorized read-only helpers under normal routing.
Bare Emil invocations stop at a greeting; include the concrete task. See `/agent-routing` for invocation restrictions.
Codex 0.164 discovery exposes enabled:true with no implicit-invocation policy;
auto-trigger suppression there is UNPROVEN. Invoke this skill explicitly in briefs.

Install: use golem-install's `repoint-skills.mjs --source <golem-powers> --vendor-skills`
(dry-run), then `--apply`. It verifies manifest hashes, copies a durable pinned payload
under ~/.golems/vendor/design-skills/, and links the providers selected in manifest.json (with per-skill overrides).
Release installs refresh existing design links automatically. An older installer may miss the first upgrade, so rerun the update from the new release.
Claude uses the official plugin; Codex and Cursor use the vendored pin, with hash and version drift checked against `plugins/frontend-design` in the official marketplace (version from `.claude-plugin/plugin.json`).
See `/agent-routing` for the roles and usage constraints of every installed provider.
Gemini/agy get none. Add providers only after authorization.
Do not use ~/.agents/skills because Gemini/agy exposure is forbidden.

Refresh: `.github/workflows/design-skill-updates.yml` checks both upstreams daily
at 06:43 UTC when `vars.DESIGN_SKILL_UPDATES == 'true'`; explicit manual dispatch
on master can run regardless of that variable. It copies only the six selected skill payloads
as inert data; changed payload hashes or official plugin versions update manifest/VENDOR pins and open a PR.
It never installs, runs upstream code, or merges. Immutable upstream-pair branches
and all-state PR lookup avoid force-pushes, duplicate proposals and reopening rejects.
Read every changed instruction/reference before merge; normal CI and independent
review apply. New scripts/types or removed files fail the copier for manual review.
Activation also needs the repository Actions setting "Allow GitHub Actions to
create and approve pull requests"; it was false at implementation time. Keep
default token permissions read, and grant write only to the proposal job.
GITHUB_TOKEN-opened PRs do not trigger pull_request CI. Start the required checks
with a maintainer push or close/reopen, or use a suitable App/user token route.
Enable DESIGN_SKILL_UPDATES only after the activation route is settled.

Manual check: `node skills/golem-powers/golem-install/scripts/vendor-skills.mjs
--check-upstream` (exit 3 drift, 2 query error). Copier: `node .../refresh-vendor.mjs
<anthropic-clone> <emil-clone> <expected-sha-A> <expected-sha-E> [--apply]`;
without --apply it writes nothing. Proposed bytes are not approval to install.
Owned vendor links move to the verified new payload on apply; old snapshots stay.
Refreshes keep this flat layout: each file is written to a temporary sibling and
renamed into place; the manifest is replaced last. An interrupted update may leave
mixed source files, which the installer's manifest hash check refuses. Retry the
refresh to finish it. Leftover `.golems-vendor-*` files from a kill are gitignored.
Installed snapshots remain intact; each owned link is replaced atomically.
Foreign links and directories still require explicit retirement. Claude's official frontend-design plugin updates independently.
