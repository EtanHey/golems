# The open snapshot is shared by every branch. Only ahead-of-base branches
# need a per-branch merged-at-head proof. Raw gh stderr never enters reports.
gh_category() {
  python3 "$SCRIPT_DIR/lib/worktree-gc-prs.py" category "$1"
}
load_open_prs() {
  local url raw parse_status=0
  plan_heads_loaded=0
  plan_heads=""
  open_pr_heads=""; open_pr_failed=""; merged_prs=""; merged_pr_failed=""; pr_slug=""
  url="$(git -C "$repo_root" config --get remote.origin.url || true)"
  [[ "$url" =~ github\.com[:/]([^/]+/[^/]+)$ ]] || return 0
  pr_slug="${BASH_REMATCH[1]%.git}"
  if ! raw="$(gh pr list --repo "$pr_slug" --state open --json headRefName,number --limit 500 2>"$REPORT_JOURNAL.gh-stderr")"; then
    open_pr_failed="open PR lookup: $(gh_category "$REPORT_JOURNAL.gh-stderr")"
  else
    open_pr_heads="$(python3 "$SCRIPT_DIR/lib/worktree-gc-prs.py" open <<< "$raw")" || parse_status=$?
    case "$parse_status" in
      0) ;;
      2) load_open_pr_pages ;;
      *) open_pr_failed="open PR lookup: invalid-or-incomplete-response" ;;
    esac
  fi
  if [[ -n "$open_pr_failed" ]]; then
    python3 "$SCRIPT_DIR/lib/worktree-gc-state.py" add "$REPORT_JOURNAL" "$repo_name" "$repo_root" - ERROR "$open_pr_failed" pr-lookup
  fi
}
load_open_pr_pages() {
  local raw
  if ! raw="$(gh api graphql --hostname github.com --paginate --slurp \
      -f owner="${pr_slug%/*}" -f name="${pr_slug#*/}" -f query='
      query($owner: String!, $name: String!, $endCursor: String) {
        repository(owner: $owner, name: $name) {
          pullRequests(states: OPEN, first: 100, after: $endCursor) {
            totalCount
            nodes { headRefName number }
            pageInfo { hasNextPage endCursor }
          }
        }
      }' 2>"$REPORT_JOURNAL.gh-stderr")"; then
    open_pr_failed="open PR lookup: $(gh_category "$REPORT_JOURNAL.gh-stderr")"
  elif ! open_pr_heads="$(python3 "$SCRIPT_DIR/lib/worktree-gc-prs.py" open-pages <<< "$raw")"; then
    open_pr_failed="open PR lookup: invalid-or-incomplete-response"
  fi
}
# Keep the snapshot in the repository subshell, never across runs. A missing
# answer is a failed proof, including when the batch returned partial data.
branch_prs() {
  local state="$1" branch="$2" fields="$3" key rows
  shift 3
  if [[ "$verdicts_only" != 1 ]]; then
    raw="$(gh pr list --repo "$pr_slug" --state "$state" --head "$branch" --limit 500 "$@" --json "$fields" 2>"$REPORT_JOURNAL.gh-stderr")"
    return
  fi
  if [[ "$plan_heads_loaded" == 0 ]]; then
    plan_heads_loaded=1
    plan_heads="$(python3 "$SCRIPT_DIR/lib/worktree-gc-prs.py" plan-heads "$pr_slug" <<< "$census" 2>"$REPORT_JOURNAL.gh-stderr")" ||
      plan_heads=""
  fi
  while IFS=$'\t' read -r key rows; do
    if [[ "$key" == "$branch" ]]; then
      raw="$rows"
      return 0
    fi
  done <<< "$plan_heads"
  return 1
}
load_merged_proof() {
  local raw
  merged_prs=""; merged_pr_failed=""
  [[ -n "$pr_slug" ]] || return 0
  local extra=() fields=headRefName,headRefOid
  if [[ "$close_mode" -eq 1 && -n "${base_branch:-}" ]]; then
    extra=(--base "$base_branch")
    fields+=,url
  fi
  local mode=merged
  if [[ "$verdicts_only" == 1 ]]; then mode=plan-merged; fi
  if ! branch_prs merged "$1" "$fields" ${extra[@]+"${extra[@]}"}; then
    merged_pr_failed="merged PR lookup: $(gh_category "$REPORT_JOURNAL.gh-stderr")"
  elif ! merged_prs="$(python3 "$SCRIPT_DIR/lib/worktree-gc-prs.py" "$mode" <<< "$raw")"; then
    merged_pr_failed="merged PR lookup: invalid-or-incomplete-response"
  fi
  if [[ -n "$merged_pr_failed" ]]; then
    python3 "$SCRIPT_DIR/lib/worktree-gc-state.py" add "$REPORT_JOURNAL" "$repo_name" "$repo_root" - ERROR "$merged_pr_failed" pr-lookup
  fi
}
head_is_merged() {
  local path="$1" branch="$2" head="${3:-HEAD}" pr_branch pr_sha pr_url
  merged_pr_url=""
  while IFS=$'\t' read -r pr_branch pr_sha pr_url; do
    [[ "$pr_branch" == "$branch" && "$pr_sha" =~ ^[0-9a-f]{40}$ ]] || continue
    if git -C "$path" merge-base --is-ancestor "$head" "$pr_sha" 2>/dev/null; then
      merged_pr_url="$pr_url"
      return 0
    fi
  done <<< "$merged_prs"
  git -C "$path" merge-base --is-ancestor "$head" "$base_ref"
}

# Read the remote's actual default (main and master may both exist).
refresh_remote_base() {
  local remote_head default_ref default_sha
  if [[ ( "$prune_plan" -eq 1 || "$sweep_preview" -eq 1 ) && "${remote_snapshot_loaded:-0}" -eq 1 ]]; then return 0; fi
  remote_snapshot_loaded=1
  local git_remote=(git)
  if [[ "$prune_plan" -eq 1 ]]; then
    git_remote=(python3 "$SCRIPT_DIR/lib/worktree-gc-remote.py" 45 git)
  fi
  base_ref=""; base_branch=""; base_reason="cannot prove origin default branch after fresh fetch"
  if [[ "$sweep_preview" -eq 1 ]]; then
    base_reason="cannot verify advertised origin HEAD using local objects"
    if remote_head="$(python3 "$SCRIPT_DIR/lib/worktree-gc-remote.py" 30 git -C "$repo_root" ls-remote --symref origin HEAD)"; then
      default_ref="$(sed -n 's/^ref: refs\/heads\/\([^[:space:]]*\)[[:space:]]HEAD$/\1/p' <<< "$remote_head")"
      default_sha="$(sed -n 's/^\([0-9a-f]*\)[[:space:]]HEAD$/\1/p' <<< "$remote_head")"
      if [[ -n "$default_ref" && "$default_sha" =~ ^[0-9a-f]{40}$ ]] &&
          git -C "$repo_root" cat-file -e "$default_sha^{commit}" 2>/dev/null; then
        base_ref="$default_sha"
        base_branch="$default_ref"
      fi
    fi
  elif ! "${git_remote[@]}" -C "$repo_root" fetch origin --quiet --prune --no-auto-maintenance \
    '+refs/heads/*:refs/remotes/origin/*'; then
    base_reason="git fetch origin failed; refusing stale judgment"
  elif remote_head="$("${git_remote[@]}" -C "$repo_root" ls-remote --symref origin HEAD)"; then
    default_ref="$(sed -n 's/^ref: refs\/heads\/\([^[:space:]]*\)[[:space:]]HEAD$/\1/p' <<< "$remote_head")"
    if [[ -n "$default_ref" ]] && git -C "$repo_root" show-ref --verify --quiet "refs/remotes/origin/$default_ref"; then
      base_ref="origin/$default_ref"
      base_branch="$default_ref"
    fi
  fi
}
