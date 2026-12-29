#!/usr/bin/env bash
# LIVE ratchet rows, lead-run after each hooks-live install (standards/ratchet.md, "Two tiers").
#
#   scripts/ratchet/live-rows.sh --merged-pr <N> --lease-pr <open PR> --lease-repo <checkout>
# Requires owner-only ~/.golems/ratchet/installed-skills.json (or RATCHET_SKILL_CONFIG).
#
# Runs the `live` rows of scripts/ratchet/rows.json against the REAL install and posts the table on
# the merged PR. Only --sync-m1 installs skills (requires Etan's authorization). Nothing is pushed.
# The human-confirm row issues ONE real lead token
# through the live golems-lead-confirm (lead key, logged to the collab) and feeds lease payloads
# scoped to --lease-pr, an open PR whose branch --lease-repo has checked out at its head.
set -euo pipefail

die() { echo "live-rows: $*" >&2; exit 2; }
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# The rows run in one slot of the heavy line: the receipt's own (post-merge-live.sh), or one taken here.
if [ -f "$HERE/../hooks/in-line.sh" ]; then
  source "$HERE/../hooks/in-line.sh"
  take_line live-rows "$HERE/live-rows.sh" "$@"
fi
MERGED="" LEASE_PR="" LEASE_REPO="" SYNC_M1=false M1_RECEIPT=not-requested
while [ $# -gt 0 ]; do
  case "$1" in
    --merged-pr) MERGED="${2:?}"; shift 2 ;;
    --lease-pr) LEASE_PR="${2:?}"; shift 2 ;;
    --lease-repo) LEASE_REPO="${2:?}"; shift 2 ;;
    --sync-m1) SYNC_M1=true; shift ;;
    --no-sync-m1) SYNC_M1=false; shift ;;
    *) die "unknown argument $1" ;;
  esac
done
[ -n "$MERGED" ] && [ -n "$LEASE_PR" ] && [ -n "$LEASE_REPO" ] || die "--merged-pr, --lease-pr and --lease-repo are required"

[ "$SYNC_M1" = false ] || python3 -B "$HERE/sync-m1.py" --check-authorization
COMMON_DIR="$(git -C "$HERE" rev-parse --git-common-dir)"
case "$COMMON_DIR" in
  /*) MAIN="$(cd "$COMMON_DIR/.." && pwd)" ;;
  *) MAIN="$(cd "$HERE/$COMMON_DIR/.." && pwd)" ;;
esac
# Fail before GitHub/lease/issuer probes if the private two-host contract is unavailable.
export RATCHET_SKILL_CONFIG="${RATCHET_SKILL_CONFIG:-$HOME/.golems/ratchet/installed-skills.json}"
python3 -B "$HERE/installed-skills.py" --check-config >/dev/null || \
  die "installed-skill-parity configuration $RATCHET_SKILL_CONFIG refused: fix the file the FAIL line above names (the owner-only requirements file lives beside the config, never in docs.local)"
REPO_SLUG="EtanHey/golems"
read -r LEASE_HEAD LEASE_BRANCH < <(gh pr view "$LEASE_PR" --repo "$REPO_SLUG" --json headRefOid,headRefName -q '"\(.headRefOid) \(.headRefName)"')
[ "$(git -C "$LEASE_REPO" rev-parse HEAD)" = "$LEASE_HEAD" ] || die "--lease-repo is not at PR #$LEASE_PR's head"
LIVE_HEAD="$(git -C "$MAIN/.worktrees/hooks-live" rev-parse HEAD)"
RUN="$MAIN/docs.local/ratchet-runs/live-pr$MERGED-$(date +%Y%m%dT%H%M%S)"
mkdir -p "$RUN"
PR_BODY_FILE="$RUN/pr-body.md"
if ! gh api "repos/$REPO_SLUG/pulls/$MERGED" --jq .body > "$PR_BODY_FILE"; then
  die "cannot fetch body for PR #$MERGED; refusing to post a table without its rulings"
fi

if [ "$SYNC_M1" = true ]; then
  VERSION="$(python3 -c 'from datetime import datetime, timezone; import sys; print(datetime.fromtimestamp(int(sys.argv[1]), timezone.utc).strftime("%Y.%m.%d") + "-" + sys.argv[2][:7])' "$(git -C "$MAIN" show -s --format=%ct "$LIVE_HEAD")" "$LIVE_HEAD")"
  if python3 -B "$HERE/sync-m1.py" "$LIVE_HEAD" "$VERSION" "$RUN/m1-sync" > "$RUN/m1-sync.log" 2>&1; then
    cat "$RUN/m1-sync.log"
    M1_RECEIPT="$(sed -n 's/^m1-receipt: //p' "$RUN/m1-sync.log" | tail -1)"
    M1_RECEIPT="${M1_RECEIPT:-unavailable}"
  else
    status=$?; cat "$RUN/m1-sync.log" >&2; exit "$status"
  fi
fi

# The probe must not dirty the live tree it measures (the issuer's bytecode was the 10-06 specimen).
export PYTHONDONTWRITEBYTECODE=1
export RATCHET_HOME="$HOME" RATCHET_PUSH_REPO="$LEASE_REPO" RATCHET_BRANCH="$LEASE_BRANCH" RATCHET_PR_HEAD="$LEASE_HEAD"
export RATCHET_CLONE="$HOME/Gits/golems"
node "$HERE/run-rows.mjs" --rows "$HERE/rows.json" --runner live --head "$LIVE_HEAD" --cwd "$(cd "$HERE/../.." && pwd)" --out "$RUN/results.json"
# Direction is checked against the live commit's first parent (the master it was merged onto).
node "$HERE/table.mjs" --rows "$HERE/rows.json" --results "$RUN/results.json" --head "$LIVE_HEAD" --runner live \
  --base-ref "$(git -C "$MAIN" rev-parse "$LIVE_HEAD^1")" \
  --pr-body-file "$PR_BODY_FILE" \
  --marker golems-ratchet-live --title "Ratchet table (LIVE rows, post-merge, hooks-live@${LIVE_HEAD:0:8}; m1-receipt: $M1_RECEIPT)" \
  --repo "$REPO_SLUG" --pr "$MERGED" --author "$(gh api user -q .login)" --out "$RUN/table.md"
