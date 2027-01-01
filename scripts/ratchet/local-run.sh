#!/usr/bin/env bash
# Mac ratchet rows for a golems PR (standards/ratchet.md; the lead ruled the scratch-HOME shape).
#
#   scripts/ratchet/local-run.sh --pr <N> [--head <pending-push-sha>] [--install <sha>] [--private-manifest <file>]
#                                [--private-file <name>=<path>]... [--with <sha>]... [--no-post] [--keep]
#                                [--pr-body-file <path>]
#
# Installs <sha> (default: the PR head) with the REAL installer, the real hook interpreter, real
# git/ssh-keygen/gh and the real private regression gate, into a SCRATCH HOME under
# ~/.local/state/golems/ratchet-runs/, outside every repository: the guards' own suites decide by
# repository ancestry, so a HOME inside a checkout flips their verdicts. Logs, results and the
# table go to <repo>/docs.local/ratchet-runs/. The live install (~/.claude, ~/.codex, hooks-live) is never
# read for writing or touched. Then it runs the `mac` rows of scripts/ratchet/rows.json and, for a
# PR-head run, upserts the head-SHA-bound table that the CI `ratchet` job requires on guarded paths.
#
# The fixture human+lead keys are generated here; their allowed_signers fingerprint replaces the
# owner's pin in a scratch-only commit on top of <sha> (published only to a local bare repo). A tree with NO pin stays
# unpinned, so an unpinned bug commit still replays as the bug it was.
#
# --install <bug sha>, --private-manifest and --private-file replay a row's bug state. --with <sha>
# cherry-picks a commit onto the scratch tree first (e.g. a test-only fix a historical SHA lacks);
# it is logged. Replays never post: the table is printed and saved under the run directory.
# --pr-body-file supplies rulings for replay/no-post tables. Posting always fetches the PR's body.
set -euo pipefail

die() { echo "local-run: $*" >&2; exit 2; }

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# The whole table runs in one slot of the heavy line: the push's own, or one taken here.
if [ -f "$HERE/../hooks/in-line.sh" ]; then
  source "$HERE/../hooks/in-line.sh"
  take_line mac-table "$HERE/local-run.sh" "$@"
fi

BATCH_TIP="" PR="" PUSH_HEAD="" INSTALL="" PRIVATE_MANIFEST="" PR_BODY_FILE="" POST=1 KEEP=0
declare -a PRIVATE_FILES=() WITH=()
while [ $# -gt 0 ]; do
  case "$1" in
    --pr) PR="${2:?}"; shift 2 ;;
    --head) PUSH_HEAD="${2:?}"; shift 2 ;;
    --batch-tip) BATCH_TIP="${2:?}"; shift 2 ;;
    --install) INSTALL="${2:?}"; shift 2 ;;
    --private-manifest) PRIVATE_MANIFEST="${2:?}"; shift 2 ;;
    --private-file) PRIVATE_FILES+=("${2:?}"); shift 2 ;;
    --with) WITH+=("${2:?}"); shift 2 ;;
    --pr-body-file) PR_BODY_FILE="${2:?}"; shift 2 ;;
    --no-post) POST=0; shift ;;
    --keep) KEEP=1; shift ;;
    *) die "unknown argument $1" ;;
  esac
done
[ -n "$PR" ] || die "--pr <number> is required (the lease probe is scoped to a real open PR)"

MAIN="$(cd "$(git -C "$HERE" rev-parse --path-format=absolute --git-common-dir)/.." && pwd)"
REPO_SLUG="EtanHey/golems"
REAL_HOME="$HOME"

# Resolve inside Node before changing HOME: runtime shims can prepend their own
# runtime directory. Match install-hooks.mjs pathNode(), not process.execPath.
NODE="$(node -e 'const r = require("node:child_process").spawnSync("sh", ["-c", "command -v node"], {stdio: "inherit"}); process.exit(r.status ?? 1);')" \
  || die "cannot resolve node"
case "$NODE" in /*) ;; *) die "no absolute node on PATH" ;; esac
[ -x "$NODE" ] || die "node is not executable: $NODE"
export PATH="$(dirname "$NODE"):$PATH"
NODE_VERSION="$("$NODE" --version)" || die "cannot read node version: $NODE"

for attempt in 0 1 2 3 4 5 6; do
  read -r HEAD BRANCH STATE BASE < <(gh pr view "$PR" --repo "$REPO_SLUG" --json headRefOid,headRefName,state,baseRefOid -q '"\(.headRefOid) \(.headRefName) \(.state) \(.baseRefOid)"')
  [ "$STATE" = "OPEN" ] || die "PR #$PR is $STATE; the lease probe needs an open PR"
  [ -z "$PUSH_HEAD$INSTALL$BATCH_TIP" ] || break
  remote="$(git ls-remote --exit-code "https://github.com/$REPO_SLUG.git" "refs/heads/$BRANCH")" \
    || die "cannot read remote branch $BRANCH"
  remote_head="${remote%%$'\t'*}"
  [ "$HEAD" != "$remote_head" ] || break
  [ "$attempt" -lt 6 ] || die "PR #$PR head $HEAD still differs from $BRANCH at $remote_head"
  sleep 10
done
count() { echo "$#"; }
if [ -n "$PUSH_HEAD" ]; then
  [[ "$PUSH_HEAD" =~ ^[0-9a-f]{40}$ ]] || die "--head must be a full commit SHA"
  [ -z "$INSTALL$PRIVATE_MANIFEST" ] && [ "$(count "${WITH[@]+"${WITH[@]}"}")" = 0 ] && [ "$(count "${PRIVATE_FILES[@]+"${PRIVATE_FILES[@]}"}")" = 0 ] \
    || die "--head cannot be combined with replay options"
fi
INSTALL="${INSTALL:-${PUSH_HEAD:-$HEAD}}"

# Post only a canonical PR-head run whose row scripts ARE the PR head's (lib.sh).
source "$HERE/lib.sh"
HERE_HEAD="$(git -C "$HERE" rev-parse HEAD)"
checkout_status="$(git -C "$HERE" status --porcelain)" || die "cannot check row checkout"
HERE_DIRTY=0
if [ -n "$checkout_status" ]; then HERE_DIRTY=1; fi
if [ -n "$PUSH_HEAD" ]; then
  [ "$HERE_HEAD" = "$PUSH_HEAD" ] && [ "$HERE_DIRTY" = 0 ] || die "--head requires a clean checkout at the pending commit"
fi
if [ -n "$BATCH_TIP" ]; then
  [[ "$BATCH_TIP" =~ ^[0-9a-f]{40}$ ]] && [ "$INSTALL" = "$BATCH_TIP" ] || die "--batch-tip must equal --install tip SHA"
  [ -z "$PUSH_HEAD$PRIVATE_MANIFEST" ] && [ "$(count "${WITH[@]+"${WITH[@]}"}")" = 0 ] && [ "$(count "${PRIVATE_FILES[@]+"${PRIVATE_FILES[@]}"}")" = 0 ] || die "batch tip cannot use replay overrides"
  [ "$HERE_HEAD" = "$BATCH_TIP" ] && [ "$HERE_DIRTY" = 0 ] || die "batch row scripts must be clean at tip"
  if git -C "$HERE" symbolic-ref -q HEAD >/dev/null; then die "batch row checkout must be detached"; else
    [ "$?" = 1 ] || die "cannot verify detached batch row checkout"
  fi
  POST=0
fi
MODE="$(ratchet_post_mode "$INSTALL" "${BATCH_TIP:-${PUSH_HEAD:-$HEAD}}" "$(count "${WITH[@]+"${WITH[@]}"}")" "$PRIVATE_MANIFEST" \
  "$(count "${PRIVATE_FILES[@]+"${PRIVATE_FILES[@]}"}")" "$HERE_HEAD" "$HERE_DIRTY")"
case "$MODE" in
  post) ;;
  replay*) POST=0; echo "local-run: $MODE (prints the table, never posts)" ;;
  *) [ -z "$BATCH_TIP" ] || die "$MODE"; [ "$POST" = 0 ] && echo "local-run: $MODE (allowed: --no-post)" || die "$MODE" ;;
esac

NAME="pr$PR-${INSTALL:0:12}-$(date +%Y%m%dT%H%M%S)"
RUN="$MAIN/docs.local/ratchet-runs/$NAME"
SCRATCH="$REAL_HOME/.local/state/golems/ratchet-runs/$NAME"
SH="$SCRATCH/home"
CLONE="$SH/Gits/golems"
mkdir -p "$RUN" "$SH/.claude" "$SH/.codex" "$SCRATCH/keys"
echo '{}' > "$SH/.claude/settings.json"
# The lead-token issuer logs into $CLONE's gitignored docs.local (cloned below), never a tracked folder.
echo "local-run: run dir $RUN"
printf 'local-run: node %s (%s)\n' "$NODE" "$NODE_VERSION" | tee "$RUN/node.log"

cleanup() {
  # The anchor is locked immutable (uchg) like the owner's; unlock it so the scratch can go.
  chflags -R nouchg "$SH/.config/golems/human-confirm-anchor" 2>/dev/null || true
  if [ "$KEEP" = 0 ]; then
    case "$SCRATCH" in "$REAL_HOME"/.local/state/golems/ratchet-runs/pr*) rm -rf -- "$SCRATCH" ;; esac
  fi
}
trap cleanup EXIT

if [ "$POST" = 1 ]; then
  PR_BODY_FILE="$RUN/pr-body.md"
  if ! gh api "repos/$REPO_SLUG/pulls/$PR" --jq .body > "$PR_BODY_FILE"; then
    die "cannot fetch body for PR #$PR; refusing to post a table without its rulings"
  fi
fi

# --shared borrows the real repo's objects read-only. Keep the GitHub origin for
# boundary enrollment and redirect only the installer's transport to scratch.
git clone -q --shared "$MAIN" "$CLONE"
git -C "$CLONE" remote set-url origin "https://github.com/$REPO_SLUG.git"
git -C "$CLONE" fetch -q origin "+refs/heads/*:refs/remotes/origin/*" "+refs/pull/$PR/head:refs/ratchet/pr"
git -C "$CLONE" checkout -q --detach "$INSTALL"
for extra in "${WITH[@]+"${WITH[@]}"}"; do
  git -C "$CLONE" -c user.name=ratchet-fixture -c user.email=ratchet@localhost cherry-pick "$extra" > /dev/null
  echo "local-run: scratch-only cherry-pick $extra -> $(git -C "$CLONE" rev-parse HEAD)"
done

# Fixture keys and a locked anchor, shaped exactly like the owner's.
ssh-keygen -q -t ed25519 -N '' -C ratchet-fixture-human -f "$SCRATCH/keys/human"
mkdir -p -m 700 "$SH/.config/golems/lead-signer" "$SH/.config/golems/human-confirm-anchor"
ssh-keygen -q -t ed25519 -N '' -C ratchet-fixture-lead -f "$SH/.config/golems/lead-signer/lead_ed25519"
chmod 600 "$SH/.config/golems/lead-signer/lead_ed25519"
ANCHOR="$SH/.config/golems/human-confirm-anchor/allowed_signers"
printf 'human %s\nlead %s\n' "$(cut -d' ' -f1,2 "$SCRATCH/keys/human.pub")" \
  "$(cut -d' ' -f1,2 "$SH/.config/golems/lead-signer/lead_ed25519.pub")" > "$ANCHOR"
chmod 600 "$ANCHOR"
chmod 700 "$(dirname "$ANCHOR")"
FINGERPRINT="$(shasum -a 256 "$ANCHOR" | cut -c1-64)"
chflags uchg "$ANCHOR" "$(dirname "$ANCHOR")"

PINS=skills/golem-powers/human-confirm-gate/anchor.pins
INSTALLED="$(git -C "$CLONE" rev-parse HEAD)"
if [ -f "$CLONE/$PINS" ] && grep -Eq '^[0-9a-f]{64}' "$CLONE/$PINS"; then
  sed -E -i '' "s/^[0-9a-f]{64}( .*)?\$/$FINGERPRINT ratchet-fixture/" "$CLONE/$PINS"
  git -C "$CLONE" -c user.name=ratchet-fixture -c user.email=ratchet@localhost commit -q -m "ratchet: scratch-only fixture pin" -- "$PINS"
  INSTALLED="$(git -C "$CLONE" rev-parse HEAD)"
  echo "local-run: fixture pin committed in scratch only: $INSTALLED (on $INSTALL)"
else
  echo "local-run: $INSTALL carries no owner pin; left unpinned"
fi

# The real private suites, copied into the scratch repo with their manifest paths re-rooted.
# Every file is re-hashed against the manifest; a mismatch aborts.
python3 - "$MAIN/docs.local/private-guard-suites" "$CLONE/docs.local/private-guard-suites" \
  "${PRIVATE_MANIFEST:-$MAIN/docs.local/private-guard-suites/manifest.json}" "${PRIVATE_FILES[@]+"${PRIVATE_FILES[@]}"}" <<'PY'
import hashlib, json, shutil, sys
from pathlib import Path
src, dst, manifest_path = Path(sys.argv[1]), Path(sys.argv[2]), Path(sys.argv[3])
overrides = dict(item.split('=', 1) for item in sys.argv[4:])
manifest = json.loads(manifest_path.read_text())
for entry in manifest['fixtures'] + manifest['dependencies']:
    rel = Path(entry['path']).relative_to(src)
    origin = Path(overrides.get(rel.name, entry['path']))
    target = dst / rel
    target.parent.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(origin, target)
    if hashlib.sha256(target.read_bytes()).hexdigest() != entry['sha256']:
        sys.exit(f'private file {rel} does not match its manifest hash')
    entry['path'] = str(target)
(dst / 'manifest.json').write_text(json.dumps(manifest, indent=2) + '\n')
print(f"local-run: private suites staged, expectedCases={manifest['expectedCases']}, manifest sha256={hashlib.sha256(manifest_path.read_bytes()).hexdigest()[:12]}")
PY

export GOLEMS_HEAVY_LOCK="$REAL_HOME/.local/state/golems/heavy-suite.lock"
export GH_TOKEN="${GH_TOKEN:-$(gh auth token)}"
# The scratch HOME below hides the receipt of our slot. A heavy-run from before the line does not name its place.
export GOLEMS_HEAVY_HOME="${GOLEMS_HEAVY_HOME:-$REAL_HOME}"
# A replayed commit from before the line has a private gate that refuses any held slot: it queues by its own old rules.
held="${GOLEMS_HEAVY_SUITE_HELD:-}"
grep -qs verified_nested_admission "$CLONE/scripts/hooks/private-regression-gate.py" || held=""
git init -q --bare -b master "$SCRATCH/install.git"
git -C "$CLONE" push -q "$SCRATCH/install.git" "$INSTALLED:refs/heads/master"
git -C "$CLONE" config "url.$SCRATCH/install.git.insteadOf" "https://github.com/$REPO_SLUG.git"
install_rc=0
(cd "$CLONE" && HOME="$SH" CODEX_HOME="$SH/.codex" GOLEMS_HEAVY_SUITE_HELD="$held" "$NODE" scripts/hooks/install-hooks.mjs \
  --host mbp --repo "$CLONE" --update "$INSTALLED" --apply) > "$RUN/install.log" 2>&1 || install_rc=$?
git -C "$CLONE" config --unset "url.$SCRATCH/install.git.insteadOf"
echo "$install_rc" > "$RUN/install.rc"
echo "local-run: install exit $(cat "$RUN/install.rc") (log: $RUN/install.log)"
# The second form is what a gate from before the line says; its installer then exits 1.
if expired="$(grep -E '^private regression gate: (WAIT EXPIRED|REFUSED: .*((load gate|slot wait|FIFO registration) timed out|max wait reached))' "$RUN/install.log")" \
  || [ "$(cat "$RUN/install.rc")" = 75 ]; then
  echo "local-run: WAIT EXPIRED: NOT MEASURED, no row ran and no table was made. The private suites waited for the suite lock of this machine; run this again later. ${expired:-See $RUN/install.log}" >&2
  exit 75
fi
cp -R "$CLONE/docs.local/hooks-private-gate-runs" "$RUN/" 2>/dev/null || true

# The checkout the lease payloads name: on the PR branch, push URL github.com, HEAD = PR head.
# Keep the lease pinned to GitHub's CURRENT head even when installing a pending push above.
python3 "$HERE/../repogolem/worktree-disk-floor.py" "$SCRATCH/pushwt"
git -C "$CLONE" worktree add -q -B "$BRANCH" "$SCRATCH/pushwt" "$HEAD"

export RATCHET_RUN="$RUN" RATCHET_HOME="$SH" RATCHET_CLONE="$CLONE" RATCHET_INSTALLED="$INSTALLED"
export RATCHET_PR_HEAD="$HEAD" RATCHET_BRANCH="$BRANCH" RATCHET_PUSH_REPO="$SCRATCH/pushwt"
"$NODE" "$HERE/run-rows.mjs" --rows "$HERE/rows.json" --runner mac --head "$INSTALL" --cwd "$(cd "$HERE/../.." && pwd)" --out "$RUN/results.json"

# The receipt binds the posted verdict to this run's measured outputs.
RECEIPT="$(cat "$HERE/rows.json" "$RUN/results.json" "$RUN/install.log" | shasum -a 256 | cut -c1-64)"
args=(--rows "$HERE/rows.json" --results "$RUN/results.json" --head "$INSTALL" --runner mac --producer "$HERE_HEAD" --receipt "$RECEIPT"
      --marker golems-ratchet-mac --title "Ratchet table (Mac candidate rows: real binaries, scratch HOME)"
      --out "$RUN/table.md")
# The row file comes from HERE_HEAD, even when replaying an older install.
git -C "$MAIN" fetch -q origin "$BASE" 2>/dev/null || true
START="$(git -C "$HERE" merge-base "$BASE" "$HERE_HEAD")" || die "cannot find the common ancestor of $BASE and $HERE_HEAD"
args+=(--base-ref "$START")
if [ "$START" != "$BASE" ]; then
  (cd "$HERE" && "$NODE" --input-type=module -e '
    import { readFileSync } from "node:fs";
    import { baseRowsAt } from "./table.mjs";
    const [start, base] = process.argv.slice(1);
    const current = JSON.parse(readFileSync("rows.json", "utf8")).rows;
    const known = new Set([...current, ...(baseRowsAt("rows.json", start)?.rows ?? [])].map(row => row.id));
    const missing = (baseRowsAt("rows.json", base)?.rows ?? []).map(row => row.id).filter(id => !known.has(id));
    if (missing.length) console.log("local-run: behind master, missing new rows: " + missing.join(", "));
  ' "$START" "$BASE")
fi
[ -n "$PR_BODY_FILE" ] && args+=(--pr-body-file "$PR_BODY_FILE")
if [ "$POST" = 1 ] && [ -n "$PUSH_HEAD" ]; then
  current="$(gh pr view "$PR" --repo "$REPO_SLUG" --json headRefOid,headRefName,state -q '"\(.headRefOid) \(.headRefName) \(.state)"')"
  [ "$current" = "$HEAD $BRANCH OPEN" ] || die "PR changed during the pending-head run; refusing to post"
  checkout_status="$(git -C "$HERE" status --porcelain)" || die "cannot recheck row checkout"
  [ "$(git -C "$HERE" rev-parse HEAD)" = "$PUSH_HEAD" ] && [ -z "$checkout_status" ] \
    || die "candidate checkout changed during the pending-head run; refusing to post"
fi
[ "$POST" = 1 ] && args+=(--repo "$REPO_SLUG" --pr "$PR" --author "$(gh api user -q .login)")
if [ -n "$BATCH_TIP" ]; then
  [ "$(git -C "$HERE" rev-parse HEAD)" = "$BATCH_TIP" ] && [ -z "$(git -C "$HERE" status --porcelain)" ] || die "batch instrument checkout changed during run"
fi
status=0
"$NODE" "$HERE/table.mjs" "${args[@]}" || status=$?
[ -z "$BATCH_TIP" ] || echo "<!-- ratchet-table-end: golems-ratchet-mac -->"
if [ "$POST" = 1 ] && [ -z "$PUSH_HEAD" ]; then
  # A comment does not re-trigger pull_request; re-run this head's ratchet check so it reads it.
  # Several PRs can share a head. Only a run associated with this PR alone can read its table.
  if run_id="$(gh api "repos/$REPO_SLUG/actions/workflows/ratchet.yml/runs?event=pull_request&head_sha=$HEAD&per_page=100" |
      jq -r --arg head "$HEAD" --arg pr "$PR" '
        first(.workflow_runs[] | select(.event == "pull_request" and .head_sha == $head)
          | select([.pull_requests[]?.number] == [($pr | tonumber)]) | .id | numbers)')" &&
      [[ "$run_id" =~ ^[0-9]+$ ]]; then
    job_id="$(gh run view "$run_id" --repo "$REPO_SLUG" --json jobs | jq -er '
      def job($name): [.jobs[] | select(.name == $name)] | select(length == 1) | .[0];
      select(job("ratchet-head").conclusion == "success" and job("ratchet-base").conclusion == "success")
      | job("ratchet").databaseId | numbers' || true)"
    rerun=("$run_id")
    if [[ "$job_id" =~ ^[0-9]+$ ]]; then rerun=(--job "$job_id"); fi
    gh run rerun "${rerun[@]}" --repo "$REPO_SLUG" || echo "local-run: re-run the ratchet check for $HEAD by hand"
  else
    echo "local-run: cannot identify a ratchet run for PR #$PR alone at $HEAD, skipping automatic rerun" >&2
  fi
fi
exit "$status"
