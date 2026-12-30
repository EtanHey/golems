#!/usr/bin/env bash
# AIDEV-NOTE: Bash character ranges follow locale collation. Keep every match
# and ordering decision bytewise so ambient UTF-8 locales cannot change verdicts.
export LC_ALL=C
# AIDEV-NOTE: status must never rewrite a worktree index: --apply judges
# activity by the index mtime, and the scan itself must not look like activity.
export GIT_OPTIONAL_LOCKS=0
export GIT_NO_REPLACE_OBJECTS=1
export PYTHONDONTWRITEBYTECODE=1
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd -P)"
source "$SCRIPT_DIR/lib/worktree-git-env.sh"
# Guarded retirement of ordinary and settled T3 worktrees.
# Pins: ~/.config/golems/worktree-gc-pins.txt (one absolute path or branch per line).
# Owner queue: docs.local/worktree-gc/latest.{json,md}; age is reporting only.
# Every scan updates last-run atomically; only full scans update latest.
# PR/fetch failures retain exit 0 (KEEP); processing errors exit 2, unpushed exits 3.
# Budgeted runs (WORKTREE_GC_DEADLINE=<epoch seconds>, set by the nightly wrapper; ignored
# with --path) walk worktrees in sorted repo/path order from the resume cursor
# (WORKTREE_GC_CURSOR_FILE, default ~/.local/state/golems/worktree-gc/cursor). Once the
# deadline passes they start no new worktree, log `PARTIAL: <done>/<total>, resumes at <path>`
# and exit 4. Every run finishes at least one worktree or repository before it may stop, and
# repositories with no linked worktree skip the remote and PR setup. Only --apply writes the cursor, and
# a run that reaches the last worktree deletes it. Exit 2 outranks 4, and 4 outranks 3.
# WORKTREE_GC_TIMING=<file> appends per-step and per-worktree millisecond timings to <file>.
# Test adapters: WORKTREE_GC_T3_DB, WORKTREE_GC_REPORT_DIR, WORKTREE_GC_PINS_FILE.
# WORKTREE_GC_T3_ROOTS adds newline-separated managed roots (canonicalized).

usage() {
  local command
  command="$(basename "$0")"
  printf 'Usage: %s [--dry-run | --prune-plan [--verdicts-only] | --apply [--ordinary-only]] [--idle-hours <n>] [--repo <path> | --path <worktree>]\n' "$command"
  printf '       %s --close --repo <path> --path <worktree> [--archive-only]\n' "$command"
  printf '       %s --close --sweep [--root <dir>]... (--dry-run | --apply)\n' "$command"
}

canonical_path() {
  local candidate="$1"

  if [[ -d "$candidate" ]]; then
    (cd "$candidate" && pwd -P)
  else
    printf '%s\n' "$candidate"
  fi
}

sweep_path_in_scope() {
  local path="$1" root
  [[ "$scoped_sweep" -eq 1 ]] || return 0
  for root in "${sweep_roots[@]}"; do
    if [[ "$path" == "$root" || "$path" == "${root%/}/"* ]]; then
      # Check registered spelling and physical path. A symlink may have moved
      # the checkout outside the operator's selected directory.
      [[ "$(canonical_path "$path")" == "$path" ]]
      return
    fi
  done
  return 1
}

normalize_reason() {
  local reason="$1"

  reason="${reason//$'\n'/; }"
  printf '%s\n' "$reason"
}

emit_row() {
  local repo_name="$1"
  local worktree_path="$2"
  local branch="$3"
  local dirty="$4"
  local ahead="$5"
  local verdict="$6"
  local reason="$7"
  local row

  reason="$(normalize_reason "$reason")"
  if [[ -n "${PLAN_TSV:-}" ]]; then
    python3 "$SCRIPT_DIR/lib/worktree-gc-plan.py" append "$PLAN_TSV" "$repo_name" "$worktree_path" "$branch" "$verdict" "$reason" || exit 2
  fi
  row="$repo_name · $worktree_path · $branch · dirty=$dirty · ahead=$ahead · $verdict · $reason"
  if [[ "$sweep_preview" -eq 1 ]]; then
    local file_bytes=UNKNOWN drop_bytes=UNKNOWN busy=UNKNOWN size_row
    if size_row="$(python3 "$SCRIPT_DIR/lib/worktree-archive.py" close "$worktree_path" "$repo_root" \
        "${sweep_head:-}" "$branch" "" "" plan)" && [[ "$size_row" == *$'\t'* ]]; then
      IFS=$'\t' read -r file_bytes drop_bytes <<< "$size_row"
    fi
    if [[ -f "${WORKTREE_GC_FILES_SNAPSHOT:-}" ]]; then
      local busy_rc=0
      python3 "$SCRIPT_DIR/lib/worktree-gc-t3.py" files-unused "$worktree_path" || busy_rc=$?
      case "$busy_rc" in 0) busy=no ;; 3) busy=yes ;; esac
    fi
    if [[ "$scoped_sweep" -eq 0 && ( "$verdict" == "REMOVE" || "$verdict" == "would remove (dry run)" ) ]]; then
      if [[ "$file_bytes" == UNKNOWN || "$busy" != no ]]; then
        verdict=KEEP-undetermined
        reason="archive inventory or idle proof unavailable: $size_row"
        [[ "$busy" != yes ]] || verdict=KEEP-live
      fi
    elif [[ "$scoped_sweep" -eq 1 && "$verdict" == REMOVE && "$busy" == yes ]]; then
      reason="$reason. Open files alone do not block the ordinary collector. Process CWDs inside the worktree block removal."
    fi
    row="$worktree_path · $branch · ${sweep_merged:-UNKNOWN} · busy=$busy · would-file=$file_bytes · would-drop=$drop_bytes · close-verdict=$verdict · $reason"
  fi
  printf '%s\n' "$row" >> "$LOG_FILE"
  printf '%s\n' "$row"
  # The disk row consumes stdout only. Owner reports measure sizes again.
  if [[ "$verdicts_only" -eq 1 ]]; then return 0; fi
  case "$verdict" in
    KEEP-dirty|KEEP-unmerged|KEEP-unpushed|KEEP-live|KEEP-detached|KEEP-reflog|KEEP-undetermined|KEEP-busy|KEEP-out-of-scope|KEEP-marker)
      # Only sibling exclusions join the owner queue; unrelated namespaces stay
      # outside this report. Filesystem discovery still cannot authorize removal.
      if [[ "$verdict" == KEEP-out-of-scope ]]; then
        [[ -n "${sibling_root:-}" && ( "$worktree_path" == "$sibling_root" || "$worktree_path" == "$sibling_root/"* ) ]] || return 0
      fi
      local report_detail
      report_detail="$(python3 "$SCRIPT_DIR/lib/worktree-gc-state.py" add "$REPORT_JOURNAL" \
        "$repo_name" "$worktree_path" "$branch" "$verdict" "$reason" 2>&1)" ||
        report_detail="report row failed: $worktree_path; $report_detail"
      if [[ -n "$report_detail" ]]; then
        printf '%s\n' "$report_detail" >> "$LOG_FILE" || true
        printf '%s\n' "$report_detail" || true
      fi ;;
  esac
}

is_tool_managed_worktree() {
  local repo_root="$1"
  local worktree_path="$2"
  local canonical_home
  local repo_cmux_prefix="$repo_root/.cmux/worktrees/"
  local codex_workflows_prefix

  canonical_home="$(canonical_path "$HOME")"
  codex_workflows_prefix="$canonical_home/Gits/worktrees/.codex-workflows/"

  [[ "$worktree_path/" == "$repo_cmux_prefix"* ]] ||
    [[ "$worktree_path/" == "$codex_workflows_prefix"* ]]
}

read_worktree_status() {
  local worktree_path="$1"

  # AIDEV-NOTE: Untracked files hidden by user configuration are local-only
  # data and force KEEP. Ignored files do not block (Etan 2026-10-06,
  # superseding #664), but --apply archives every ignored path that is not a
  # regenerable cache (scripts/lib/worktree-archive.py REGENERABLE) first.
  git -C "$worktree_path" -c status.showUntrackedFiles=all \
    status --porcelain --untracked-files=all
}

# --- --apply (lane close + nightly prune) -----------------------------------
# AIDEV-NOTE: #664 (f68dc738) retired --apply; Etan's 2026-10-06 21:50 ruling
# ("nightly prune") revived it. #664's revival bar is met above (fresh fetch via
# an explicit refspec, ls-files -v hidden flags, submodule refusal, fail closed)
# and the runtime guards below also fail closed: a check that cannot run KEEPs.

# Lists this user's processes. The first line is the number of ps itself: exec keeps
# it, and no lsof look can ever have seen that process.
list_own_processes() {
  exec bash -c 'printf "%s\n" "$$"; exec ps -o pid=,stat=,lstart= -u "$1"' _ "$(id -u)" 2>/dev/null
}

# One look with lsof between two process lists. Adds to live_cwds, so that a later
# look never forgets a process an earlier one saw, and fills live_reason.
# Every process listed AFTER a look and not seen in it is remembered with its start
# time, whether it was there before the look or not, when that look asks for another one.
# A remembered process is settled only when a later look sees it (same start time)
# with its folder, or when it is gone.
# A look passes only when nothing remembered is open AND it saw every process that
# was there both before and after it. This now holds for the FIRST look too: one
# missed steady process asks for another look instead of passing on 90 percent.
# Processes born during the passing look itself are judged by today's 90 percent
# rule; that small remainder cannot be closed with these tools.
# After the last look anything open means undetermined and the tree stays, with
# the count in the reason. Return 2 to retry and 1 for a failed or blind probe.
look_at_live_cwds() {
  local out
  local rc=0
  local ps_before
  local ps_after
  local seen_pids=" "
  local pid state started ps_self
  local -a before_start=() missed_start=()
  local still_missing=0
  local before_count=0
  local lsof_count=0
  local after_count=0
  local after_seen=0
  local steady_count=0
  local steady_seen=0
  local line
  local look_cwds=""

  if ! ps_before="$(list_own_processes)"; then
    live_reason="ps failed; cannot cross-check lsof coverage"
    return 1
  fi
  out="$(lsof -a -u "$(id -u)" -d cwd -Fpn 2>/dev/null)" || rc=$?
  if [[ "$rc" -ne 0 ]]; then
    live_reason="lsof exited $rc (partial view); refusing to treat that as idle"
    return 1
  fi
  if ! ps_after="$(list_own_processes)"; then
    live_reason="ps failed; cannot cross-check lsof coverage"
    return 1
  fi
  while IFS= read -r line; do
    case "$line" in
      p*) pid=${line#p} ;;
      n?*) look_cwds+="${line#n}"$'\n'
           if [[ -n "${pid:-}" ]]; then
             lsof_count=$((lsof_count + 1)); seen_pids+="$pid "; pid=""
           fi ;;
    esac
  done <<< "$out"
  live_cwds+="$look_cwds"
  live_reason="cannot cross-check process identities for lsof"
  ps_before=${ps_before#*$'\n'}
  ps_self=${ps_after%%$'\n'*}
  ps_after=${ps_after#*$'\n'}
  while read -r pid state started; do
    [[ "$pid" =~ ^[1-9][0-9]*$ ]] || return 1
    before_count=$((before_count + 1))
    before_start[pid]="$started"
  done <<< "$ps_before"
  # Rebuild the list on each look so processes that exited drop out.
  while read -r pid started; do
    if [[ -n "$pid" ]]; then missed_start[pid]="$started"; fi
  done <<< "$missed_rows"
  missed_rows=""
  while read -r pid state started; do
    [[ "$pid" =~ ^[1-9][0-9]*$ ]] || return 1
    if [[ "$pid" == "$ps_self" ]]; then continue; fi
    # A dead process its parent has not collected yet has no folder and does no work.
    # Linux shows Zl when only the main thread ended: the other threads still work.
    if [[ "$seen_pids" != *" $pid "* && "$state" == Z* && "$state" != *l* ]]; then continue; fi
    after_count=$((after_count + 1))
    if [[ -n "${missed_start[pid]+set}" ]]; then
      [[ -n "$started" && "${missed_start[pid]}" == "$started" ]] || return 1
      if [[ "$seen_pids" == *" $pid "* ]]; then
        [[ "${before_start[pid]:-}" == "$started" ]] || return 1
      else
        still_missing=$((still_missing + 1))
      fi
    fi
    if [[ -n "${before_start[pid]+set}" ]]; then
      [[ "${before_start[pid]}" == "$started" ]] || return 1
      steady_count=$((steady_count + 1))
      if [[ "$seen_pids" == *" $pid "* ]]; then steady_seen=$((steady_seen + 1)); fi
    fi
    if [[ "$seen_pids" == *" $pid "* ]]; then
      after_seen=$((after_seen + 1))
    else
      missed_rows+="$pid $started"$'\n'
    fi
  done <<< "$ps_after"
  if [[ -z "$look_cwds" ]]; then
    live_reason="lsof listed no process cwd; refusing to treat that as idle"
    return 1
  fi
  # A sandboxed or blind lsof exits 0 yet sees almost nothing (#703 R1 3i).
  live_reason="lsof saw $lsof_count of $before_count processes, $steady_seen of the $steady_count that stayed, $after_seen of the $after_count there afterwards ($((after_count - after_seen)) unresolved); refusing to treat that as idle"
  if (( steady_count == 0 || steady_seen * 10 < steady_count * 9 )); then return 1; fi
  if (( still_missing )); then return 2; fi
  if (( steady_seen < steady_count )); then return 2; fi
  if (( after_seen * 10 < after_count * 9 )); then return 2; fi
}

# AIDEV-NOTE: in-use = any of this user's processes has its cwd inside (lsof),
# or a cmux-registered agent whose pid is alive was launched inside. A partial
# view is not proof: lsof exiting non-zero, or an unreadable registry, KEEPs.
refresh_live_cwds() {
  local look
  local rc
  local missed_rows=""

  if [[ "$apply" -eq 0 && "${live_snapshot_loaded:-0}" -eq 1 ]]; then
    return "${live_snapshot_rc:-1}"
  fi
  live_cwds=""
  agent_cwds=""
  if ! command -v lsof >/dev/null 2>&1; then
    live_reason="lsof unavailable; cannot prove no process uses the worktree"
    return 1
  fi
  # On a small busy machine every look can meet new processes; one look takes 0.1 s.
  for look in 1 2 3 4 5 6 7 8; do
    rc=0
    look_at_live_cwds || rc=$?
    [[ "$rc" -eq 2 ]] || break
  done
  if [[ "$rc" -ne 0 ]]; then
    if [[ -n "$missed_rows" ]]; then
      look="$(ps -o pid=,stat=,ucomm= -p "$(awk 'NF && NR <= 3 {printf "%s%s", s, $1; s = ","}' <<< "$missed_rows")" 2>/dev/null | tr -s ' \n' ' ')" || true
      live_reason+="; not seen: ${look:-gone since}"
    fi
    return 1
  fi
  if [[ "$registry_required" -eq 1 || -e "$cmux_registry" || -L "$cmux_registry" ]]; then
    if [[ ! -f "$cmux_registry" || ! -r "$cmux_registry" ]] ||
        ! agent_cwds="$(python3 "$SCRIPT_DIR/lib/worktree-registry-cwds.py" "$cmux_registry")"; then
      live_reason="cmux registry missing, unreadable or invalid: $cmux_registry"
      return 1
    fi
  fi
}

# Exact line membership without grep (a missing grep must not fail open).
line_in() {
  local needle="$1"
  local haystack="$2"
  local line

  while IFS= read -r line; do
    [[ "$line" == "$needle" ]] && return 0
  done <<< "$haystack"
  return 1
}

path_has_cwd_in() {
  local worktree_path="$1"
  local cwds="$2"
  local cwd

  while IFS= read -r cwd; do
    [[ -n "$cwd" ]] || continue
    [[ "$cwd" == "$worktree_path" || "$cwd" == "$worktree_path/"* ]] && return 0
  done <<< "$cwds"
  return 1
}

source "$SCRIPT_DIR/lib/worktree-gc-prs.sh"
source "$SCRIPT_DIR/lib/worktree-gc-t3.sh"

check_keep_marker() {
  local path="$1" branch="$2" report_expired="${3:-0}" admin detail rc=0
  if ! admin="$(git -C "$path" rev-parse --absolute-git-dir)"; then
    emit_row "$repo_name" "$path" "$branch" not-checked not-checked KEEP-undetermined "cannot locate KEEP marker"
    return 1
  fi
  if [[ ! -e "$admin/golems-keep.json" && ! -L "$admin/golems-keep.json" ]]; then return 0; fi
  detail="$(python3 "$SCRIPT_DIR/lib/worktree-gc-state.py" keep-marker "$admin" 2>&1)" || rc=$?
  if [[ "$rc" -ne 0 ]]; then
    emit_row "$repo_name" "$path" "$branch" not-checked not-checked KEEP-marker "${detail:-WARNING: KEEP marker status unavailable}"
    return 1
  fi
  if [[ "$report_expired" -eq 1 && -n "$detail" ]]; then
    printf '%s · %s\n' "$path" "$detail" | tee -a "$LOG_FILE"
  fi
}

check_owner_guards() {
  local path="$1" branch="$2" pins detail rc=0
  local pin_file="${WORKTREE_GC_PINS_FILE:-$HOME/.config/golems/worktree-gc-pins.txt}"
  detail="$(python3 "$SCRIPT_DIR/lib/worktree-gc-state.py" live-symlink "$path" 2>&1)" || rc=$?
  if [[ "$rc" -ne 0 ]]; then
    local verdict=KEEP-undetermined
    [[ "$rc" -eq 3 ]] && verdict=KEEP-live
    emit_row "$repo_name" "$path" "$branch" not-checked not-checked "$verdict" "${detail:-live symlink scan failed}"
    return 1
  fi
  if [[ -e "$pin_file" || -L "$pin_file" ]]; then
    if ! pins="$(python3 "$SCRIPT_DIR/lib/worktree-gc-state.py" pins "$pin_file")"; then
      emit_row "$repo_name" "$path" "$branch" not-checked undetermined KEEP-undetermined "cannot read pins"
      return 1
    fi
    if line_in "$(canonical_path "$path")" "$pins" || line_in "$branch" "$pins"; then
      emit_row "$repo_name" "$path" "$branch" not-checked not-checked KEEP-pinned "optional pin file"
      return 1
    fi
  fi
  rc=0
  detail="$(gc_probe t3-state-unproven python3 "$SCRIPT_DIR/lib/worktree-gc-state.py" t3 "$path")" || rc=$?
  if [[ "$rc" -ne 0 ]]; then
    local verdict=KEEP-undetermined
    [[ "$rc" -eq 3 ]] && { verdict=KEEP-live; detail=t3-binding-live; }
    emit_row "$repo_name" "$path" "$branch" not-checked undetermined "$verdict" "$detail"
    return 1
  fi
}

# Prints "<created> <newest>": the admin dir's commondir mtime (written once by
# `git worktree add`) and the newest of it and HEAD/index/COMMIT_EDITMSG/logs/HEAD.
worktree_times() {
  local worktree_path="$1"
  local admin created newest mtime f

  admin="$(git -C "$worktree_path" rev-parse --absolute-git-dir)" || return 1
  created="$(portable_stat mtime "$admin/commondir")" || return 1
  mtime="$(portable_stat mtime "$admin/HEAD")" || return 1
  newest="$mtime"
  (( created > newest )) && newest="$created"
  for f in index COMMIT_EDITMSG logs/HEAD; do
    [[ -e "$admin/$f" ]] || continue
    mtime="$(portable_stat mtime "$admin/$f")" || return 1
    (( mtime > newest )) && newest="$mtime"
  done
  printf '%s %s\n' "$created" "$newest"
}

# AIDEV-NOTE: the ONE freshness decision for every mode (dry run, prune plan,
# apply, T3). Dry run once skipped it and reported REMOVE for a worktree a
# worker had created minutes earlier (golemsgreen-w3, 2026-11-26). The creation
# floor is not waivable: --idle-hours 0 still keeps a tree created under
# FRESH_FLOOR_SECONDS ago, with or without --path. Returns 1 after emitting a
# KEEP row; returns 0 when the tree is old and idle enough to judge further.
check_fresh() {
  local worktree_path="$1" branch_display="$2" times created newest now
  # Explicit close is a parent-owned disposition, never an age-based sweep.
  if [[ "$close_mode" -eq 1 && -n "$only_worktree" ]]; then return 0; fi

  if ! times="$(worktree_times "$worktree_path")"; then
    emit_row "$repo_name" "$worktree_path" "$branch_display" 0 0 \
      KEEP-undetermined "cannot read worktree creation or activity times"
    return 1
  fi
  read -r created newest <<< "$times"
  now="$(date +%s)"
  if (( now - newest < idle_seconds )); then
    emit_row "$repo_name" "$worktree_path" "$branch_display" 0 0 \
      KEEP-active "created or HEAD/index/commit activity within ${idle_hours}h"
    return 1
  fi
  if (( now - created < FRESH_FLOOR_SECONDS )); then
    emit_row "$repo_name" "$worktree_path" "$branch_display" 0 0 \
      KEEP-active "created under $((FRESH_FLOOR_SECONDS / 60))m ago; --idle-hours cannot waive this floor"
    return 1
  fi
}

archive_ignored() {
  local worktree_path="$1"
  local head_sha="$2"
  archive_dir="$repo_root/docs.local/worktree-archive/$(basename "$worktree_path")"
  if [[ -e "$archive_dir" || -L "$archive_dir" ]]; then
    archive_dir+="-${head_sha:0:12}"
    # A late KEEP leaves a completed copy. Never reuse it as proof for this
    # attempt. Leave incomplete destinations for the archiver to refuse.
    local fallback="$archive_dir" attempt=2
    while [[ ! -L "$archive_dir" && -f "$archive_dir/RECEIPT.tsv" && ! -L "$archive_dir/RECEIPT.tsv" ]]; do
      archive_dir="$fallback-$attempt"
      attempt=$((attempt + 1))
    done
    if [[ -L "$archive_dir" ]]; then
      archive_detail="archive destination already exists: $archive_dir. Inspect the link before retrying."
      return 1
    fi
  fi
  archive_detail="$(python3 "$SCRIPT_DIR/lib/worktree-archive.py" archive "$worktree_path" "$archive_dir")" || return 1
  # No copy was made for cache-only trees. Never credit a previous run's copy.
  if [[ "$archive_detail" == "no archive needed "* ]]; then archive_dir=""; fi
}

check_live_cwds() {
  local worktree_path="$1" branch_display="$2"
  if ! refresh_live_cwds; then
    emit_row "$repo_name" "$worktree_path" "$branch_display" "0" "0" \
      "KEEP-undetermined" "$live_reason"
    return 1
  fi
  if [[ "$close_mode" -eq 0 || -z "$only_worktree" ]] &&
      path_has_cwd_in "$worktree_path" "$live_cwds"; then
    emit_row "$repo_name" "$worktree_path" "$branch_display" "0" "0" \
      "KEEP-live" "a running process has its cwd inside the worktree"
    return 1
  fi
  if path_has_cwd_in "$worktree_path" "$agent_cwds"; then
    emit_row "$repo_name" "$worktree_path" "$branch_display" "0" "0" \
      "KEEP-live" "a live cmux-registered agent was launched inside the worktree"
    return 1
  fi
}

apply_removal() {
  local worktree_path="$1"
  local branch_display="$2"
  local head_sha

  if [[ "$archive_only" -eq 0 ]]; then
    check_live_cwds "$worktree_path" "$branch_display" || return 0
  fi
  if ! head_sha="$(git -C "$worktree_path" rev-parse HEAD)"; then
    emit_row "$repo_name" "$worktree_path" "$branch_display" "0" "0" \
      "KEEP-undetermined" "cannot resolve HEAD"
    return 0
  fi
  if [[ -n "${admitted_head:-}" && "$head_sha" != "$admitted_head" ]]; then
    emit_row "$repo_name" "$worktree_path" "$branch_display" not-checked undetermined KEEP-undetermined "HEAD changed after merge proof"
    return 0
  fi
  local nested
  local nested_rc=0
  nested="$(python3 "$SCRIPT_DIR/lib/worktree-archive.py" nested-git "$worktree_path")" || nested_rc=$?
  if [[ "$nested_rc" -ne 0 ]]; then
    emit_row "$repo_name" "$worktree_path" "$branch_display" "0" "0" \
      "KEEP-undetermined" "nested git repository or unscannable tree: ${nested:-scan failed}"
    return 0
  fi
  if [[ "$archive_only" -eq 1 ]]; then
    # Synchronous filing runs under T3's own settle-terminal guard. It does
    # not normalize or remove source files and does not take the removal lock.
    close_selected "$worktree_path" "$branch_display" "$head_sha"
    return
  fi
  local protection_detail
  if ! protection_detail="$(python3 "$SCRIPT_DIR/lib/worktree-delete-check.py" "$worktree_path")"; then
    emit_row "$repo_name" "$worktree_path" "$branch_display" "0" "0" \
      "KEEP-undetermined" "${protection_detail:-deletion permission scan failed}"
    return 0
  fi
  if [[ "$apply" -eq 0 ]]; then
    if [[ "$is_t3" -eq 1 && "$prune_plan" -eq 0 ]]; then
      emit_row "$repo_name" "$worktree_path" "$branch_display" 0 0 "would remove (dry run)" "archive verification required before removal"
      return 0
    fi
    emit_row "$repo_name" "$worktree_path" "$branch_display" "0" "0" \
      "REMOVE" "eligible prune plan; archive verification required before removal"
    return 0
  fi
  locked_removal "$worktree_path" "$branch_display" "$head_sha"
}

# The parent subshell owns fd 9; every archive/remove child runs with it closed.
# flock on the inherited open-file description survives the short Perl acquirer.
locked_removal() (
  local worktree_path="$1" branch_display="$2" head_sha="$3"
  local lock="${GOLEMS_HEAVY_LOCK:-$HOME/.local/state/golems/heavy-suite.lock}"
  if ! mkdir -p "$(dirname "$lock")" || ! exec 9>>"$lock"; then
    emit_row "$repo_name" "$worktree_path" "$branch_display" 0 0 \
      KEEP-undetermined "cannot open heavy-suite lock: $lock"
    return 0
  fi
  local rc=0
  perl -MFcntl=:flock -MErrno=EAGAIN,EWOULDBLOCK -e '
    flock(STDIN, LOCK_EX | LOCK_NB) and exit 0;
    exit(($! == EAGAIN || $! == EWOULDBLOCK) ? 75 : 74);
  ' <&9 || rc=$?
  if [[ "$rc" -ne 0 ]]; then
    local verdict=KEEP-undetermined reason="cannot acquire heavy-suite lock: $lock"
    if [[ "$rc" -eq 75 ]]; then
      verdict=KEEP-busy; reason="heavy-suite lock held; next night retries"
      if [[ "$close_mode" -eq 1 ]]; then reason="heavy-suite lock held"; fi
    fi
    (emit_row "$repo_name" "$worktree_path" "$branch_display" 0 0 "$verdict" "$reason") 9>&-
    return 0
  fi
  # Do not release exclusion early on shutdown. Nightly still kills this whole
  # process group after its grace period; children never inherit the lock fd.
  trap '' TERM INT HUP
  if [[ "$close_mode" -eq 1 && -n "$only_worktree" ]]; then
    (close_selected "$worktree_path" "$branch_display" "$head_sha") 9>&-
  else
    (archive_and_remove "$worktree_path" "$branch_display" "$head_sha") 9>&-
  fi
)

close_selected() {
  local worktree_path="$1" branch="$2" head="$3" mode=remove detail
  unset WORKTREE_GC_SYMLINK_SNAPSHOT
  if ! check_owner_guards "$worktree_path" "$branch"; then return 1; fi
  if [[ "$is_t3" -eq 1 ]]; then
    if ! t3_settle_guard "$worktree_path" "$branch"; then return 1; fi
    mode=file
  fi
  check_keep_marker "$worktree_path" "$branch" || return 1
  if ! detail="$(python3 "$SCRIPT_DIR/lib/worktree-archive.py" close "$worktree_path" "$repo_root" \
        "$head" "$branch" "${merged_pr_url:-}" "$base_ref" "$mode" 2>&1)"; then
    emit_row "$repo_name" "$worktree_path" "$branch" not-checked undetermined KEEP-undetermined "$detail"
    return 1
  fi
  printf '%s\n' "$detail" | tee -a "$LOG_FILE"
}

notice() {
  python3 "$SCRIPT_DIR/lib/worktree-gc-notice.py" "$1" "$repo_root" "${@:2}"
}

notice_gate() {
  local path="$1" branch="$2" head="$3" phase="$4" admin current reason
  [[ "$nightly_notice" == 1 ]] || return 0
  if ! admin="$(git -C "$path" rev-parse --absolute-git-dir)" ||
      ! current="$(git -C "$path" rev-parse HEAD)" || [[ "$current" != "$head" ]]; then
    emit_row "$repo_name" "$path" "$branch" 0 0 KEEP-undetermined "identity changed during notice check"
    return 1
  fi
  if ! reason="$(notice gate "$path" "$branch" "$admin" "$head" "$phase" 2>&1)"; then
    emit_row "$repo_name" "$path" "$branch" 0 0 KEEP-announced "$reason"
    printf '%s\n' "$reason" >&2
    exit 2
  fi
  if [[ -n "$reason" ]]; then
    emit_row "$repo_name" "$path" "$branch" 0 0 KEEP-announced "$reason"
    return 1
  fi
}

archive_and_remove() {
  local worktree_path="$1" branch_display="$2" head_sha="$3" removed_detail
  local archive_dir verify_detail
  # AIDEV-NOTE: the first-pass classification may read the run-start symlink
  # snapshot (it costs seconds per call to walk ~/.codex live). The guard just
  # before removal never does: this runs in a subshell, so the unset stays local.
  unset WORKTREE_GC_SYMLINK_SNAPSHOT
  if ! sweep_path_in_scope "$worktree_path"; then
    emit_row "$repo_name" "$worktree_path" "$branch_display" 0 0 KEEP-out-of-scope "sweep scope changed before archival"
    return 0
  fi
  check_keep_marker "$worktree_path" "$branch_display" || return 0
  notice_gate "$worktree_path" "$branch_display" "$head_sha" initial || return 0
  if ! archive_ignored "$worktree_path" "$head_sha"; then
    emit_row "$repo_name" "$worktree_path" "$branch_display" "0" "0" \
      "KEEP-undetermined" "${archive_detail:-ignored-data archive failed}"
    return 0
  fi
  check_owner_guards "$worktree_path" "$branch_display" || return 0
  check_fresh "$worktree_path" "$branch_display" || return 0
  if [[ "$is_t3" -eq 1 ]]; then
    t3_pr_guard "$worktree_path" "$branch_display" || return 0
    t3_guard "$worktree_path" "$branch_display" || return 0
  fi
  # Revalidate sibling identity after archival and the last owner-state awaits.
  if [[ -n "$sibling_root" && "$worktree_path" == "$sibling_root/"* ]] &&
      ! sibling_path_safe "$worktree_path"; then
    emit_row "$repo_name" "$worktree_path" "$branch_display" 0 0 KEEP-out-of-scope "sibling identity changed before removal"
    return 0
  fi
  if ! sweep_path_in_scope "$worktree_path"; then
    emit_row "$repo_name" "$worktree_path" "$branch_display" 0 0 KEEP-out-of-scope "sweep scope changed before removal"
    return 0
  fi
  # A durable intent must succeed before the destructive call (nightly crash evidence).
  check_keep_marker "$worktree_path" "$branch_display" || return 0
  notice_gate "$worktree_path" "$branch_display" "$head_sha" final || return 0
  check_live_cwds "$worktree_path" "$branch_display" || return 0
  emit_row "$repo_name" "$worktree_path" "$branch_display" "0" "0" "REMOVING" "$archive_detail"
  # Git's own clean check does not cover ignored files. Keep this last.
  if ! verify_detail="$(python3 "$SCRIPT_DIR/lib/worktree-archive.py" verify "$worktree_path" "$archive_dir" 2>&1)"; then
    emit_row "$repo_name" "$worktree_path" "$branch_display" 0 0 KEEP-undetermined "${verify_detail:-archive recheck failed}"
    return 0
  fi
  # Never --force: git itself refuses a tree that became unclean meanwhile.
  if ! git -C "$repo_root" worktree remove "$worktree_path"; then
    emit_row "$repo_name" "$worktree_path" "$branch_display" "0" "0" \
      "KEEP-undetermined" "git worktree remove refused"
    return 0
  fi
  removed_detail="clean; represented by $base_ref or a SHA-qualified merged PR; $archive_detail"
  emit_row "$repo_name" "$worktree_path" "$branch_display" "0" "0" "REMOVED" "$removed_detail"
  if [[ "$nightly_notice" == 1 ]]; then
    notice queue-removed "$worktree_path" "$branch_display" "$head_sha" "$archive_detail"
  fi
}

has_hidden_index_flags() {
  local index_flags="$1"
  local index_line

  while IFS= read -r index_line; do
    case "$index_line" in
      [a-z]\ *|S\ *) return 0 ;;
    esac
  done <<< "$index_flags"

  return 1
}

# The sibling namespace is admitted only for the matching main under HOME/Gits.
# Census membership is necessary; filesystem discovery below can only emit KEEP.
sibling_path_safe() {
  local path="$1" top common expected
  [[ -n "$sibling_root" && "$path" == "$sibling_root/"?* ]] || return 1
  [[ "${path#"$sibling_root/"}" != */* ]] || return 1
  [[ ! -L "$sibling_root" && ! -L "$path" && -d "$path" ]] || return 1
  [[ "$(cd "$path" && pwd -P)" == "$path" ]] || return 1
  top="$(git -C "$path" rev-parse --show-toplevel)" || return 1
  [[ "$top" == "$path" ]] || return 1
  common="$(git -C "$path" rev-parse --git-common-dir)" || return 1
  [[ "$common" == /* ]] || common="$path/$common"
  expected="$(git -C "$repo_root" rev-parse --absolute-git-dir)" || return 1
  [[ "$(canonical_path "$common")" == "$expected" ]] || return 1
  line_in "$path" "$(git -C "$repo_root" worktree list --porcelain | sed -n 's/^worktree //p')"
}

report_sibling_exclusions() {
  local entry
  [[ -n "$sibling_root" && -z "$only_worktree" ]] || return 0
  # A mid-repo cursor restored these rows. A repo-boundary cursor has no path.
  if [[ "$publish_report" == 1 && "$repo_root" == "$cursor_repo" && -n "$cursor_path" ]]; then
    return 0
  fi
  if [[ -L "$sibling_root" ]]; then
    emit_row "$repo_name" "$sibling_root" - not-checked not-checked KEEP-out-of-scope "symlinked sibling root refused"
    return 0
  fi
  [[ -d "$sibling_root" ]] || return 0
  for entry in "$sibling_root/"* "$sibling_root/".[!.]* "$sibling_root/"..?*; do
    [[ -e "$entry" || -L "$entry" ]] || continue
    line_in "$entry" "$census_paths" && continue
    emit_row "$repo_name" "$entry" - not-checked not-checked KEEP-out-of-scope "not a registered same-repo sibling worktree (symlinks refused)"
  done
}

process_worktree_block() {
  local worktree_path="$block_worktree"
  local branch_ref="$block_branch"
  local locked_reason="$block_locked"
  local branch_display
  local canonical_worktree
  local dirty_output
  local index_entries
  local index_flags
  local remote_contains
  local ahead
  local t3_root
  local is_t3=0
  local admitted_head=""
  local sweep_merged=UNKNOWN sweep_head=""

  [[ -n "$worktree_path" ]] || return 0
  sweep_path_in_scope "$worktree_path" || return 0

  # Refuse aliases before canonicalization can hide a sibling symlink.
  if [[ -n "$sibling_root" && "$worktree_path" == "$sibling_root/"* ]] &&
      ! sibling_path_safe "$worktree_path"; then
    [[ -z "$only_worktree" || "$worktree_path" == "$only_worktree" ]] || return 0
    only_seen=1
    emit_row "$repo_name" "$worktree_path" "${branch_ref#refs/heads/}" not-checked not-checked KEEP-out-of-scope "sibling identity unproven or symlink path refused"
    return 0
  fi
  canonical_worktree="$(canonical_path "$worktree_path")"
  if [[ "$canonical_worktree" == "$main_root" || "$canonical_worktree" == "$repo_root" ]]; then
    return 0
  fi
  if [[ -n "$only_worktree" && "$canonical_worktree" != "$only_worktree" ]]; then
    return 0
  fi
  only_seen=1

  if [[ -n "$branch_ref" ]]; then
    branch_display="${branch_ref#refs/heads/}"
  else
    branch_display="(detached)"
  fi
  if [[ "$sweep_preview" -eq 1 ]]; then
    sweep_merged=UNKNOWN
    sweep_head="$(git -C "$worktree_path" rev-parse --verify HEAD 2>/dev/null)" || sweep_head=""
    if [[ -n "$sweep_head" && -n "$base_ref" ]]; then
      if git -C "$worktree_path" merge-base --is-ancestor "$sweep_head" "$base_ref"; then
        sweep_merged=MERGED
      else
        if [[ "$branch_display" != '(detached)' ]]; then load_merged_proof "$branch_display"; fi
        if head_is_merged "$worktree_path" "$branch_display"; then
          sweep_merged=MERGED
        elif [[ -z "$merged_pr_failed" ]]; then
          sweep_merged=NOT-MERGED
        fi
      fi
    fi
  fi

  # A failed repository is never eligible, including detached/tool-managed trees.
  if [[ -n "$repo_failure" ]]; then
    emit_row "$repo_name" "$worktree_path" "$branch_display" not-checked undetermined \
      KEEP-undetermined "$repo_stage: $repo_failure"
    return 0
  fi

  while IFS= read -r t3_root; do
    if [[ "$canonical_worktree" == "$t3_root" || "$canonical_worktree" == "$t3_root/"* ]]; then
      is_t3=1
    fi
  done <<< "$t3_roots"

  if is_tool_managed_worktree "$repo_root" "$canonical_worktree"; then
    if [[ "$prune_plan" -eq 1 || "$sweep" -eq 1 ]]; then
      emit_row "$repo_name" "$worktree_path" "$branch_display" not-checked not-checked KEEP-tool-managed "tool-managed namespace"
    fi
    return 0
  fi

  # AIDEV-NOTE: hooks-live is the pinned source of every wired hook; removing it
  # dangles them all. Kept even if someone unlocked it.
  if [[ "$canonical_worktree" == "$repo_root/.worktrees/hooks-live" ]]; then
    check_owner_guards "$worktree_path" "$branch_display" || return 0
    emit_row "$repo_name" "$worktree_path" "$branch_display" "not-checked" \
      "not-checked" "KEEP-pinned" "hook source pinned by scripts/hooks/install-hooks.sh"
    return 0
  fi

  if [[ "$canonical_worktree/" == *"/.claude/worktrees/"* ]]; then
    emit_row "$repo_name" "$worktree_path" "$branch_display" "not-checked" \
      "not-checked" "KEEP-pinned" "Claude Code manages .claude/worktrees itself"
    return 0
  fi

  local scope_name="${canonical_worktree#"$main_root/.worktrees/"}"
  if [[ "$is_t3" -eq 0 && ( "$canonical_worktree" != "$main_root/.worktrees/"?* || "$scope_name" == */* ) ]] &&
      ! sibling_path_safe "$worktree_path"; then
    emit_row "$repo_name" "$worktree_path" "$branch_display" "not-checked" \
      "not-checked" "KEEP-out-of-scope" "not under a managed .worktrees or same-repo sibling root"
    return 0
  fi
  check_keep_marker "$worktree_path" "$branch_display" 1 || return 0
  check_owner_guards "$worktree_path" "$branch_display" || return 0
  if [[ "$is_t3" -eq 1 ]]; then
    if [[ "$ordinary_only" -eq 1 ]]; then
      emit_row "$repo_name" "$worktree_path" "$branch_display" not-checked undetermined KEEP-out-of-scope "T3's adapter owns removal"
      return 0
    fi
    if [[ "$close_mode" -eq 1 && -n "$only_worktree" ]]; then
      if [[ "$archive_only" -ne 1 ]]; then
        emit_row "$repo_name" "$worktree_path" "$branch_display" not-checked undetermined KEEP-out-of-scope "T3's adapter owns removal"
        return 0
      fi
      t3_settle_guard "$worktree_path" "$branch_display" || return 0
    else
      t3_guard "$worktree_path" "$branch_display" || return 0
    fi
  elif [[ "$archive_only" -eq 1 ]]; then
    emit_row "$repo_name" "$worktree_path" "$branch_display" not-checked undetermined KEEP-out-of-scope "settle filing expects a T3 worktree"
    return 0
  fi

  if [[ -n "$locked_reason" ]]; then
    emit_row "$repo_name" "$worktree_path" "$branch_display" "not-checked" \
      "undetermined" "KEEP-undetermined" "worktree is locked: $locked_reason"
    return 0
  fi

  if [[ -n "$branch_ref" ]]; then
    if [[ -n "$open_pr_failed" ]]; then
      emit_row "$repo_name" "$worktree_path" "$branch_display" "not-checked" \
        "undetermined" "KEEP-undetermined" "pr-lookup: $open_pr_failed"
      return 0
    fi
    if line_in "$branch_display" "$open_pr_heads"; then
      emit_row "$repo_name" "$worktree_path" "$branch_display" "not-checked" \
        "not-checked" "KEEP-open-pr" "branch has an open PR (live lane, parked or not)"
      if [[ "$archive_only" -eq 1 ]]; then found_unpushed=1; fi
      return 0
    fi
  fi

  if [[ "$is_t3" -eq 1 && "$archive_only" -eq 0 ]]; then
    t3_pr_guard "$worktree_path" "$branch_display" || return 0
  fi

  local other
  while IFS= read -r other; do
    if [[ -n "$other" && "$other" != "$worktree_path" && "$other" == "$worktree_path/"* ]]; then
      emit_row "$repo_name" "$worktree_path" "$branch_display" "not-checked" \
        "undetermined" "KEEP-undetermined" "another worktree is nested inside: $other"
      return 0
    fi
  done <<< "$census_paths"

  if [[ -z "$base_ref" ]]; then
    emit_row "$repo_name" "$worktree_path" "$branch_display" "not-checked" \
      "undetermined" "KEEP-undetermined" "$base_reason"
    return 0
  fi

  if ! index_entries="$(git -C "$worktree_path" ls-files --stage)"; then
    emit_row "$repo_name" "$worktree_path" "$branch_display" "undetermined" \
      "undetermined" "KEEP-undetermined" "git index scan failed"
    return 0
  fi
  if [[ "$index_entries" == 160000\ * || "$index_entries" == *$'\n160000 '* ]]; then
    emit_row "$repo_name" "$worktree_path" "$branch_display" "not-checked" \
      "undetermined" "KEEP-undetermined" \
      "contains submodule; local-only submodule data cannot be fully classified"
    return 0
  fi
  if ! index_flags="$(git -C "$worktree_path" ls-files -v)"; then
    emit_row "$repo_name" "$worktree_path" "$branch_display" "undetermined" \
      "undetermined" "KEEP-undetermined" "git index flag scan failed"
    return 0
  fi
  # AIDEV-NOTE: assume-unchanged and skip-worktree deliberately hide tracked
  # paths from porcelain, so a clean status cannot prove absence of local data.
  if has_hidden_index_flags "$index_flags"; then
    emit_row "$repo_name" "$worktree_path" "$branch_display" "not-checked" \
      "undetermined" "KEEP-undetermined" \
      "tracked paths use an assume-unchanged or skip-worktree index flag"
    return 0
  fi

  if ! dirty_output="$(read_worktree_status "$worktree_path")"; then
    # AIDEV-NOTE: A temporarily unavailable worktree is the normal state of a
    # tree on an unmounted volume or a machine resuming from sleep.
    emit_row "$repo_name" "$worktree_path" "$branch_display" "undetermined" \
      "undetermined" "KEEP-undetermined" "git status failed"
    return 0
  fi
  if [[ -n "$dirty_output" && "$close_mode" -eq 0 ]]; then
    emit_row "$repo_name" "$worktree_path" "$branch_display" "1" \
      "not-checked" "KEEP-dirty" "uncommitted files"
    return 0
  fi

  if [[ -z "$branch_ref" ]]; then
    if ! remote_contains="$(git -C "$worktree_path" branch -r --contains HEAD)"; then
      emit_row "$repo_name" "$worktree_path" "$branch_display" "0" \
        "undetermined" "KEEP-detached" "remote containment check failed"
      return 0
    fi
    if [[ -z "$remote_contains" ]]; then
      emit_row "$repo_name" "$worktree_path" "$branch_display" "0" \
        "not-checked" "KEEP-detached" "HEAD is not contained by a remote branch"
      return 0
    fi
  fi

  if ! admitted_head="$(git -C "$worktree_path" rev-parse --verify HEAD)" ||
      ! ahead="$(git -C "$worktree_path" rev-list --count "${base_ref}..$admitted_head")"; then
    emit_row "$repo_name" "$worktree_path" "$branch_display" "0" \
      "unresolvable" "KEEP-unpushed" "cannot resolve commits against $base_ref"
    found_unpushed=1
    return 0
  fi
  if [[ "$ahead" -ne 0 ]]; then
    if [[ "$is_t3" -eq 0 || "$archive_only" -eq 1 ]]; then load_merged_proof "$branch_display"; fi
    if [[ -n "$merged_pr_failed" ]]; then
      emit_row "$repo_name" "$worktree_path" "$branch_display" 0 undetermined KEEP-undetermined "$merged_pr_failed"
      return 0
    fi
    if ! head_is_merged "$worktree_path" "$branch_display" "$admitted_head"; then
      emit_row "$repo_name" "$worktree_path" "$branch_display" "0" \
        "$ahead" "KEEP-unpushed" "$ahead commit(s) absent from $base_ref and merged PR heads"
      found_unpushed=1
      return 0
    fi
  fi
  if [[ "$close_mode" -eq 1 && -n "$only_worktree" && "$ahead" -eq 0 && "$branch_display" != '(detached)' ]]; then
    load_merged_proof "$branch_display"
    head_is_merged "$worktree_path" "$branch_display" || return 1
  fi

  refresh_remote_base
  if [[ -z "$base_ref" ]]; then
    emit_row "$repo_name" "$worktree_path" "$branch_display" "0" \
      "undetermined" "KEEP-undetermined" "$base_reason"
    return 0
  fi

  if ! index_entries="$(git -C "$worktree_path" ls-files --stage)"; then
    emit_row "$repo_name" "$worktree_path" "$branch_display" "undetermined" \
      "undetermined" "KEEP-undetermined" "git index scan failed during final verdict recheck"
    return 0
  fi
  if [[ "$index_entries" == 160000\ * || "$index_entries" == *$'\n160000 '* ]]; then
    emit_row "$repo_name" "$worktree_path" "$branch_display" "not-checked" \
      "undetermined" "KEEP-undetermined" \
      "contains submodule; local-only submodule data cannot be fully classified"
    return 0
  fi
  if ! index_flags="$(git -C "$worktree_path" ls-files -v)"; then
    emit_row "$repo_name" "$worktree_path" "$branch_display" "undetermined" \
      "undetermined" "KEEP-undetermined" \
      "git index flag scan failed during final verdict recheck"
    return 0
  fi
  if has_hidden_index_flags "$index_flags"; then
    emit_row "$repo_name" "$worktree_path" "$branch_display" "not-checked" \
      "undetermined" "KEEP-undetermined" \
      "tracked paths use an assume-unchanged or skip-worktree index flag"
    return 0
  fi

  if ! dirty_output="$(read_worktree_status "$worktree_path")"; then
    emit_row "$repo_name" "$worktree_path" "$branch_display" "undetermined" \
      "undetermined" "KEEP-undetermined" "git status failed during final verdict recheck"
    return 0
  fi
  if [[ -n "$dirty_output" && "$close_mode" -eq 0 ]]; then
    emit_row "$repo_name" "$worktree_path" "$branch_display" "1" \
      "not-checked" "KEEP-dirty" "became dirty before final verdict"
    return 0
  fi

  if [[ -z "$branch_ref" ]]; then
    if ! remote_contains="$(git -C "$worktree_path" branch -r --contains HEAD)"; then
      emit_row "$repo_name" "$worktree_path" "$branch_display" "0" \
        "undetermined" "KEEP-detached" "remote containment recheck failed"
      return 0
    fi
    if [[ -z "$remote_contains" ]]; then
      emit_row "$repo_name" "$worktree_path" "$branch_display" "0" \
        "not-checked" "KEEP-detached" "HEAD lost remote containment before final verdict"
      return 0
    fi
  fi

  if ! admitted_head="$(git -C "$worktree_path" rev-parse --verify HEAD)" ||
      ! ahead="$(git -C "$worktree_path" rev-list --count "${base_ref}..$admitted_head")"; then
    emit_row "$repo_name" "$worktree_path" "$branch_display" "0" \
      "unresolvable" "KEEP-unpushed" "cannot re-resolve commits against $base_ref"
    found_unpushed=1
    return 0
  fi
  if [[ "$ahead" -ne 0 ]] && ! head_is_merged "$worktree_path" "$branch_display" "$admitted_head"; then
    emit_row "$repo_name" "$worktree_path" "$branch_display" "0" \
      "$ahead" "KEEP-unpushed" "$ahead commit(s) absent from freshly revalidated $base_ref"
    found_unpushed=1
    return 0
  fi

  local reflog_only
  if ! reflog_only="$(git -C "$worktree_path" log -g --format=%H HEAD |
      git -C "$worktree_path" rev-list --stdin --not --branches --remotes --tags)"; then
    emit_row "$repo_name" "$worktree_path" "$branch_display" "0" "0" \
      "KEEP-undetermined" "cannot classify HEAD reflog history"
    return 0
  fi
  if [[ -n "$reflog_only" ]]; then
    emit_row "$repo_name" "$worktree_path" "$branch_display" "0" "0" \
      "KEEP-reflog" "HEAD reflog contains commits unreachable from branches, remotes or tags"
    return 0
  fi

  local private_refs
  if ! private_refs="$(git -C "$worktree_path" for-each-ref --format='%(refname)' refs/worktree refs/bisect refs/rewritten)"; then
    emit_row "$repo_name" "$worktree_path" "$branch_display" "0" "0" \
      "KEEP-undetermined" "cannot enumerate per-worktree refs"
    return 0
  fi
  if [[ -n "$private_refs" ]]; then
    emit_row "$repo_name" "$worktree_path" "$branch_display" "0" "0" \
      "KEEP-worktree-refs" "per-worktree refs protect local history or operation state"
    return 0
  fi

  check_fresh "$worktree_path" "$branch_display" || return 0
  if [[ "$apply" -eq 1 || "$prune_plan" -eq 1 || "$is_t3" -eq 1 || "$sweep" -eq 1 ]]; then
    apply_removal "$worktree_path" "$branch_display"
    return 0
  fi
  emit_row "$repo_name" "$worktree_path" "$branch_display" "0" "0" \
    "REMOVE" "eligible; report only; clean and fully represented by $base_ref"
}

timed_worktree_block() {
  if [[ -z "$gc_timing" || -z "$block_worktree" ]]; then
    process_worktree_block
    return
  fi
  local start
  start="$(gc_now_ms)"
  process_worktree_block
  printf 'worktree %s ms %s\n' "$(( $(gc_now_ms) - start ))" "$block_worktree" >> "$gc_timing"
}

deadline_passed() {
  (( $(date +%s) >= gc_deadline ))
}

# Budgeted sweeps judge linked worktrees in path order so the resume cursor names
# a stable position. Paths before the cursor in the cursor's repo were judged by an
# earlier run of this cycle. Once one worktree is done, a passed deadline stops the
# sweep before the next one starts; the current worktree always finishes.
process_census_budgeted() {
  local -a paths=() branches=() locks=()
  local line n=-1 idx entry order
  while IFS= read -r line; do
    case "$line" in
      worktree\ *) n=$((n + 1)); paths[n]="${line#worktree }"; branches[n]=""; locks[n]="" ;;
      branch\ *) branches[n]="${line#branch }" ;;
      locked) locks[n]="locked" ;;
      locked\ *) locks[n]="${line#locked }" ;;
    esac
  done <<< "$census"

  # Entry 0 is the main checkout, which is never a candidate.
  order="$(for ((idx = 1; idx <= n; idx++)); do printf '%s\t%d\n' "${paths[idx]}" "$idx"; done | sort)"
  while IFS= read -r entry; do
    [[ -n "$entry" ]] || continue
    idx="${entry##*$'\t'}"
    block_worktree="${paths[idx]}"
    if [[ "$repo_root" == "$cursor_repo" && "$block_worktree" < "$cursor_path" ]]; then
      continue
    fi
    if (( budget_done + budget_repos > 0 )) && deadline_passed; then
      budget_stop="$block_worktree"
      return 0
    fi
    block_branch="${branches[idx]}"
    block_locked="${locks[idx]}"
    timed_worktree_block
    budget_done=$((budget_done + 1))
  done <<< "$order"
}

process_repo() {
  local requested_repo="$1"
  local census
  local repo_failure=""
  local repo_stage=""
  local line

  if ! repo_root="$(golems_main_repo "$requested_repo")"; then
    printf 'Refusing --repo: must be the main repository toplevel: %s\n' "$requested_repo" >&2
    return 2
  fi

  if ! census="$(git -C "$repo_root" worktree list --porcelain)"; then
    printf 'Could not list worktrees for %s\n' "$repo_root" >&2
    return 2
  fi
  # Independently verify the census agrees with the validated main root.
  main_root="$(canonical_path "$(sed -n '1s/^worktree //p' <<< "$census")")"
  [[ "$main_root" == "$repo_root" ]] || { echo "Main census root mismatch" >&2; return 2; }
  repo_name="$(basename "$repo_root")"
  census_paths="$(sed -n 's/^worktree //p' <<< "$census")"
  if [[ "$nightly_notice" == 1 ]]; then
    local notice_error
    if ! notice_error="$(notice begin 2>&1)"; then
      while IFS= read -r line; do
        [[ "$line" == "$main_root" ]] && continue
        emit_row "$repo_name" "$line" - not-checked undetermined KEEP-announced "$notice_error"
      done <<< "$census_paths"
      printf '%s\n' "$notice_error" >&2
      return 2
    fi
  fi
  sibling_root=""
  if [[ "$repo_root" == "$(canonical_path "$HOME")/Gits/$repo_name" ]]; then
    sibling_root="$repo_root-worktrees"
  fi
  if [[ "$sweep" -eq 0 ]]; then report_sibling_exclusions; fi
  if [[ "$scoped_sweep" -eq 1 ]]; then
    local candidate has_scoped_worktree=0
    while IFS= read -r candidate; do
      if [[ "$candidate" != "$main_root" ]] && sweep_path_in_scope "$candidate"; then
        has_scoped_worktree=1
        break
      fi
    done <<< "$census_paths"
    [[ "$has_scoped_worktree" -eq 1 ]] || return 0
  fi
  # No candidate means no plan or apply verdict needs a remote proof. Apply once
  # fetched every empty repository too, and on a large fleet a prefix of empty
  # repositories could outrun the whole nightly limit before the first worktree.
  if [[ ( "$prune_plan" -eq 1 || "$apply" -eq 1 || "$sweep" -eq 1 ) && "$census_paths" == "$main_root" ]]; then
    return 0
  fi
  load_open_prs
  remote_snapshot_loaded=0
  refresh_remote_base
  if [[ -z "$base_ref" && -z "$repo_failure" ]]; then
    repo_failure="$base_reason"
    repo_stage=fetch
  fi
  if [[ -n "$repo_failure" ]]; then
    python3 "$SCRIPT_DIR/lib/worktree-gc-state.py" add "$REPORT_JOURNAL" \
      "$repo_name" "$repo_root" "-" ERROR "$repo_failure" "$repo_stage"
  fi

  block_worktree=""
  block_branch=""
  block_locked=""
  if [[ "$budgeted" -eq 1 ]]; then
    process_census_budgeted
    return 0
  fi
  while IFS= read -r line; do
    if [[ -z "$line" ]]; then
      timed_worktree_block
      block_worktree=""
      block_branch=""
      block_locked=""
      continue
    fi

    case "$line" in
      worktree\ *) block_worktree="${line#worktree }" ;;
      branch\ *) block_branch="${line#branch }" ;;
      locked) block_locked="locked" ;;
      locked\ *) block_locked="${line#locked }" ;;
    esac
  done <<< "$census"
  timed_worktree_block
  if [[ "$close_mode" -eq 1 && -n "$only_worktree" && "$only_seen" -eq 1 ]]; then
    # A guarded KEEP is nonzero for explicit callers. T3 treats a proven
    # unmerged checkout as a successful no-op.
    if [[ "$archive_only" -eq 1 && "$found_unpushed" -eq 1 ]]; then return 0; fi
    if ! grep -Eq '^worktree-close: (removed|filed) ' "$LOG_FILE"; then return 1; fi
  fi
  # AIDEV-NOTE: never `git worktree prune` here (#703 R1 M1): it drops the
  # registration of a KEEP worktree that is only temporarily away, orphaning
  # its commits. `git worktree remove` already deletes its own admin entry.
}

explicit_repo=""
only_worktree=""
only_seen=0
registry_required=0
[[ "${WORKTREE_GC_CMUX_REGISTRY+x}" == x ]] && registry_required=1
cmux_registry="${WORKTREE_GC_CMUX_REGISTRY-$HOME/.cmuxlayer/session-registry.jsonl}"
apply=0
prune_plan=0
verdicts_only=0
close_mode=0
archive_only=0
ordinary_only=0
sweep=0
sweep_preview=0
scoped_sweep=0
sweep_roots=()
dry_requested=0
idle_hours=6
while [[ $# -gt 0 ]]; do
  case "$1" in
    --dry-run)
      dry_requested=1
      shift
      ;;
    --close) close_mode=1; shift ;;
    --archive-only) archive_only=1; shift ;;
    --ordinary-only) ordinary_only=1; shift ;;
    --sweep) sweep=1; shift ;;
    --root)
      root_arg="${2:-}"
      [[ "$root_arg" == /* || -z "$root_arg" ]] || root_arg="./$root_arg"
      if [[ ! -d "$root_arg" || -L "${root_arg%/}" ]] ||
          ! root="$(cd -- "$root_arg" && pwd -P)" ||
          [[ "$root" != "$(cd -- "$root_arg" && pwd -L)" ]]; then
        printf 'Refusing --root: must be a directory without symlinks: %s\n' "${2:-}" >&2
        exit 2
      fi
      sweep_roots+=("$root")
      scoped_sweep=1
      shift 2
      ;;
    --apply)
      apply=1
      shift
      ;;
    --prune-plan)
      prune_plan=1
      shift
      ;;
    --verdicts-only) verdicts_only=1; shift ;;
    --idle-hours)
      if [[ $# -lt 2 || ! "$2" =~ ^[0-9]+$ ]]; then
        usage >&2
        exit 2
      fi
      # Strip leading zeros before Bash arithmetic (octal) and bound the
      # conversion to seconds to a signed 64-bit result.
      idle_hours="${2#"${2%%[!0]*}"}"
      idle_hours="${idle_hours:-0}"
      if (( ${#idle_hours} > 16 || idle_hours > 9223372036854775807 / 3600 )); then
        printf 'Idle window too large\n' >&2
        exit 2
      fi
      shift 2
      ;;
    --path)
      if [[ $# -lt 2 || ! -d "$2" ]]; then
        printf 'Not a worktree directory: %s\n' "${2:-}" >&2
        exit 2
      fi
      # A symlink (or a path through one) could resolve into another repo.
      if [[ -L "${2%/}" || "$(cd "$2" && pwd -P)" != "$(cd "$2" && pwd -L)" ]]; then
        printf 'Refusing --path through a symlink: %s\n' "$2" >&2
        exit 2
      fi
      only_worktree="$(canonical_path "$2")"
      shift 2
      ;;
    --repo)
      if [[ $# -lt 2 ]]; then
        usage >&2
        exit 2
      fi
      explicit_repo="$2"
      shift 2
      ;;
    -h|--help)
      usage
      exit 0
      ;;
    *)
      printf 'Unknown argument: %s\n' "$1" >&2
      usage >&2
      exit 2
      ;;
  esac
done

if [[ "$close_mode" -eq 1 && -n "$only_worktree" && -n "$explicit_repo" && "$sweep" -eq 0 && "$dry_requested" -eq 0 && "$scoped_sweep" -eq 0 ]]; then
  apply=1
elif [[ "$close_mode" -eq 1 && "$sweep" -eq 1 && "$apply" -ne "$dry_requested" && \
        -z "$only_worktree" && -z "$explicit_repo" && "$archive_only" -eq 0 && "$prune_plan" -eq 0 && \
        ( "$scoped_sweep" -eq 1 || "$apply" -eq 0 ) ]]; then
  sweep_preview="$dry_requested"
  if [[ "$scoped_sweep" -eq 1 ]]; then
    # Scoped plan and apply judge candidates with the ordinary collector's
    # gates, including dirty and T3 checks. Explicit one-path close differs.
    close_mode=0
    ordinary_only=1
  fi
elif [[ "$close_mode" -eq 1 || "$archive_only" -eq 1 || "$sweep" -eq 1 || "$scoped_sweep" -eq 1 ]]; then
  usage >&2
  exit 2
fi

if [[ "$verdicts_only" -eq 1 && "$prune_plan" -ne 1 ]]; then
  usage >&2
  exit 2
fi
if [[ "$apply" -eq 1 && "$dry_requested" -eq 1 ]]; then
  printf 'Choose --apply or --dry-run\n' >&2
  exit 2
fi
if [[ "$apply" -eq 1 && "$prune_plan" -eq 1 ]]; then
  printf 'Choose --apply or --prune-plan\n' >&2
  exit 2
fi
if [[ "$scoped_sweep" -eq 1 && "$idle_hours" != 6 ]]; then
  printf 'Scoped sweeps use the ordinary collector idle window (6 hours)\n' >&2
  exit 2
fi

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd -P)"
# shellcheck source=lib/portable-stat.sh
source "$SCRIPT_DIR/lib/portable-stat.sh"
idle_seconds=$((idle_hours * 3600))
FRESH_FLOOR_SECONDS=3600

# Debug timing: one line per helper call and per worktree, appended to the named file.
gc_timing="${WORKTREE_GC_TIMING:-}"
if [[ -n "$gc_timing" ]]; then
  gc_now_ms() { perl -MTime::HiRes=time -e 'printf "%d\n", time * 1000'; }
  gc_timed() {
    local start rc=0 label="$1" arg skip=0
    if [[ "$1" == python3 ]]; then
      label="python3 ${2##*/} ${3:-}"
    else
      for arg in "${@:2}"; do
        if (( skip )); then skip=0; continue; fi
        case "$arg" in
          -C|-c) skip=1 ;;
          -*) ;;
          *) label="$1 $arg"; break ;;
        esac
      done
    fi
    start="$(gc_now_ms)"
    command "$@" || rc=$?
    printf 'step %s ms %s\n' "$(( $(gc_now_ms) - start ))" "$label" >> "$gc_timing"
    return "$rc"
  }
  python3() { gc_timed python3 "$@"; }
  git() { gc_timed git "$@"; }
  gh() { gc_timed gh "$@"; }
fi

# Budget and resume cursor (see the header). --path judges one tree and never budgets.
nightly_notice=0
if [[ "${WORKTREE_GC_NIGHTLY_NOTICE:-}" == 1 && "$apply" == 1 && "$close_mode" == 0 && "$sweep" == 0 ]]; then
  nightly_notice=1
fi
budgeted=0
gc_deadline=""
cursor_file="${WORKTREE_GC_CURSOR_FILE:-$HOME/.local/state/golems/worktree-gc/cursor}"
cursor_repo=""
cursor_path=""
budget_done=0
budget_stop=""
budget_stop_repo=""
budget_repos=0
if [[ -n "${WORKTREE_GC_DEADLINE:-}" && -z "$only_worktree" && "$scoped_sweep" -eq 0 ]]; then
  if [[ ! "$WORKTREE_GC_DEADLINE" =~ ^[0-9]+$ ]]; then
    printf 'Invalid WORKTREE_GC_DEADLINE: %s\n' "$WORKTREE_GC_DEADLINE" >&2
    exit 2
  fi
  budgeted=1
  gc_deadline="$WORKTREE_GC_DEADLINE"
fi

write_cursor() {
  local dir stage
  dir="$(dirname "$cursor_file")"
  mkdir -p "$dir" && chmod 700 "$dir" || return 1
  stage="$cursor_file.$$"
  # Checkpoint the owner rows and position in the same atomic replacement.
  (umask 077 && printf 'worktree-gc-cursor-v1\n%s\n%s\n' "$1" "$2" > "$stage") || return 1
  if [[ "$publish_report" == 1 ]]; then
    { printf 'owner-rows-v1\n' && cat "$REPORT_JOURNAL"; } >> "$stage" || return 1
  fi
  mv -f "$stage" "$cursor_file"
}
default_log_dir="$SCRIPT_DIR/../docs.local"
if [[ "$close_mode" -eq 1 && -n "$explicit_repo" ]]; then default_log_dir="$explicit_repo/docs.local"; fi
LOG_DIR="${WORKTREE_GC_LOG_DIR:-$default_log_dir}"
if [[ "$sweep_preview" -eq 1 ]]; then LOG_DIR="$LOG_DIR/worktree-close-preview"; fi
mkdir -p "$LOG_DIR"
LOG_FILE="$LOG_DIR/worktree-gc-$(date '+%Y%m%d-%H%M%S')-$$.log"
REPORT_JOURNAL="$LOG_FILE.rows.jsonl"
: > "$REPORT_JOURNAL"
REPORT_DIR="${WORKTREE_GC_REPORT_DIR:-$LOG_DIR/worktree-gc}"
if [[ "$sweep_preview" -eq 1 ]]; then REPORT_DIR="$LOG_DIR/report"; fi
PLAN_TSV=""
if [[ "$prune_plan" -eq 1 && "$verdicts_only" -eq 0 ]]; then
  PLAN_TSV="$LOG_FILE.plan.tsv"
  python3 "$SCRIPT_DIR/lib/worktree-gc-plan.py" init "$PLAN_TSV"
  printf 'List-only plan TSV: %s\n' "$PLAN_TSV"
fi
publish_report=0
if [[ -z "$explicit_repo" && -z "$only_worktree" && "$prune_plan" -eq 0 && "$scoped_sweep" -eq 0 ]]; then
  publish_report=1
fi
if [[ "$budgeted" == 1 && -f "$cursor_file" ]]; then
  {
    IFS= read -r cursor_version || true
    IFS= read -r cursor_repo || true
    IFS= read -r cursor_path || true
    if [[ "$cursor_version" != worktree-gc-cursor-v1 || "$cursor_repo" != /* ]]; then
      printf 'Ignoring unreadable resume cursor %s; starting a new cycle\n' "$cursor_file"
      cursor_repo=""
      cursor_path=""
    elif [[ "$publish_report" == 1 ]]; then
      if IFS= read -r marker && [[ "$marker" == owner-rows-v1 ]]; then
        cat >> "$REPORT_JOURNAL"
      else
        # A legacy or scoped cursor cannot attest to the skipped prefix.
        publish_report=0
        python3 "$SCRIPT_DIR/lib/worktree-gc-state.py" add "$REPORT_JOURNAL" \
          "$(basename "$cursor_repo")" "$cursor_repo" - ERROR "earlier owner rows unavailable" resume
      fi
    fi
  } < "$cursor_file"
fi
finish_run() {
  local rc=$?
  rm -f "$LOG_FILE.repo-state" "$LOG_FILE.repo-stderr" "$REPORT_JOURNAL.gh-stderr" \
    "$LOG_FILE.symlinks.json" ||
    printf 'scratch cleanup failed\n' >> "$LOG_FILE"
  if [[ "$apply" -eq 0 ]]; then
    rm -f "$LOG_FILE.t3.sqlite" "$LOG_FILE.t3.sqlite.pending."* \
      "$LOG_FILE.files.json" "$LOG_FILE.indexed" ||
      printf 'snapshot cleanup failed\n' >> "$LOG_FILE"
  fi
  if ! python3 "$SCRIPT_DIR/lib/worktree-gc-state.py" finish "$REPORT_JOURNAL" "$REPORT_DIR" "$rc" "$publish_report"; then
    printf 'report publish failed\n' | tee -a "$LOG_FILE" >&2
    [[ "$rc" -ne 0 ]] || rc=2
  fi
  exit "$rc"
}
trap finish_run EXIT

# A path-only lane close discovers its main root read-only, then validates it.
# An explicit --repo is never replaced by --path, regardless of argument order.
if [[ -n "$only_worktree" && -z "$explicit_repo" ]]; then
  path_census="$(git -C "$only_worktree" worktree list --porcelain)" || exit 2
  explicit_repo="$(sed -n '1s/^worktree //p' <<< "$path_census")"
fi
repos=()
unknown_roots=()
if [[ -n "$explicit_repo" ]]; then
  repos+=("$explicit_repo")
elif [[ "$sweep" -eq 1 ]]; then
  if [[ "$scoped_sweep" -eq 1 ]]; then
    roots=("${sweep_roots[@]}")
  else
    roots=("$HOME/Gits" "$HOME/.t3/worktrees")
  fi
  discovered="$(node "$SCRIPT_DIR/lib/worktree-repositories.mjs" "${roots[@]}")" || exit 2
  while IFS=$'\t' read -r kind candidate; do
    case "$kind" in
      repo) repos+=("$candidate") ;;
      unknown) unknown_roots+=("$candidate") ;;
    esac
  done <<< "$discovered"
else
  shopt -s nullglob
  for candidate in "$HOME"/Gits/*; do
    [[ -L "$candidate" ]] && continue # Alias targets are enumerated once by their real root.
    if [[ -d "$candidate/.git" ]]; then
      repos+=("$candidate")
    fi
  done
  shopt -u nullglob
fi

if [[ "${#repos[@]}" -eq 0 && "${#unknown_roots[@]}" -eq 0 ]]; then
  if [[ "$sweep" -eq 1 ]]; then
    printf 'No Git repositories found under %s\n' "${roots[@]}" >&2
  else
    printf 'No Git repositories found under %s\n' "$HOME/Gits" >&2
  fi
  exit 2
fi

# Snapshot only list/report runs. Apply always reads fresh source state.
unset WORKTREE_GC_T3_SNAPSHOT WORKTREE_GC_FILES_SNAPSHOT WORKTREE_GC_SYMLINK_SNAPSHOT WORKTREE_GC_PLAN_INDEX
live_snapshot_loaded=0
if [[ "$apply" -eq 0 ]]; then
  prefix="$LOG_FILE"
  if [[ "$verdicts_only" == 1 && -n "${WORKTREE_GC_DISK_RUN:-}" ]]; then
    prefix="$WORKTREE_GC_DISK_RUN"
  else
    plan_snapshot "$SCRIPT_DIR/lib" "$prefix" "$verdicts_only" >> "$LOG_FILE" 2>&1
  fi
  export WORKTREE_GC_T3_SNAPSHOT="$prefix.t3.sqlite"
  export WORKTREE_GC_FILES_SNAPSHOT="$prefix.files.json"
  export WORKTREE_GC_SYMLINK_SNAPSHOT="$prefix.symlinks.json"
  if [[ "$verdicts_only" == 1 && -f "$prefix.indexed" ]]; then export WORKTREE_GC_PLAN_INDEX=1; fi
  live_snapshot_rc=0
  refresh_live_cwds || live_snapshot_rc=$?
  live_snapshot_loaded=1
else
  # AIDEV-NOTE: walking ~/.codex live took 2-8 s per worktree on the M4 (223k
  # entries at depth 3), which timed out the nightly. Apply's first pass reads one
  # run-start snapshot; archive_and_remove unsets it, so the guard just before
  # removal is always live. A failed snapshot falls back to live walks.
  export WORKTREE_GC_SYMLINK_SNAPSHOT="$LOG_FILE.symlinks.json"
  python3 "$SCRIPT_DIR/lib/worktree-gc-state.py" symlinks "$WORKTREE_GC_SYMLINK_SNAPSHOT" >> "$LOG_FILE" 2>&1 ||
    unset WORKTREE_GC_SYMLINK_SNAPSHOT
fi
t3_roots="$(python3 "$SCRIPT_DIR/lib/worktree-gc-state.py" roots)"
found_unpushed=0
repo_error=0
budget_total=0
if [[ "$budgeted" -eq 1 ]]; then
  cursor_live=0
  for repo in "${repos[@]}"; do
    linked="$(git -C "$repo" worktree list --porcelain 2>/dev/null | sed -n 's/^worktree //p' | sed 1d | wc -l)" || linked=0
    budget_total=$((budget_total + linked))
    [[ -z "$cursor_repo" || "$(canonical_path "$repo")" < "$cursor_repo" ]] || cursor_live=1
  done
  # A cursor past every remaining repository (one was deleted) starts a new cycle now.
  if [[ -n "$cursor_repo" && "$cursor_live" -eq 0 ]]; then
    printf 'Resume cursor %s is past every repository; starting a new cycle\n' "$cursor_repo" | tee -a "$LOG_FILE"
    if [[ -z "$explicit_repo" && "$prune_plan" == 0 ]]; then
      : > "$REPORT_JOURNAL"
      publish_report=1
    fi
    cursor_repo=""
    cursor_path=""
  fi
  if [[ -n "$cursor_repo" ]]; then
    printf 'Resuming budgeted cycle at %s %s\n' "$cursor_repo" "${cursor_path:-(start)}" | tee -a "$LOG_FILE"
  fi
fi
for candidate in ${unknown_roots[@]+"${unknown_roots[@]}"}; do
  printf '%s · - · UNKNOWN · busy=UNKNOWN · would-file=UNKNOWN · would-drop=UNKNOWN · close-verdict=KEEP-undetermined · cannot identify repository\n' "$candidate" | tee -a "$LOG_FILE"
  python3 "$SCRIPT_DIR/lib/worktree-gc-state.py" add "$REPORT_JOURNAL" \
    "$(basename "$candidate")" "$candidate" - ERROR "cannot identify repository" discovery
  repo_error=2
done
for repo in "${repos[@]}"; do
  repo_name="$(basename "$repo")"
  if [[ "$budgeted" -eq 1 ]]; then
    repo_key="$(canonical_path "$repo")"
    # Repositories before the cursor were judged earlier in this cycle.
    [[ -z "$cursor_repo" || ! "$repo_key" < "$cursor_repo" ]] || continue
    # A finished repository counts as progress, so even a prefix of repositories
    # with no judged worktree can checkpoint at the next repository boundary.
    if (( budget_done + budget_repos > 0 )) && deadline_passed; then
      budget_stop_repo="$repo_key"
      budget_stop=""
      break
    fi
  fi
  # Do not put process_repo in an if/||: Bash would disable errexit inside
  # every removal gate. A subshell keeps it enabled and isolates repo state.
  repo_state="$LOG_FILE.repo-state"
  repo_stderr="$LOG_FILE.repo-stderr"
  set +e
  (
    set -e
    trap 'printf "%s %s %s\n%s\n%s\n" "$found_unpushed" "$only_seen" "$budget_done" "${repo_root:-}" "$budget_stop" > "$repo_state"' EXIT
    process_repo "$repo"
    if [[ "$nightly_notice" == 1 ]]; then
      # Even a repository with no linked worktrees can have undelivered archive details.
      notice_start=""
      if [[ "$cursor_repo" == "$repo_root" ]]; then notice_start="$cursor_path"; fi
      notice finish "$notice_start" "$budget_stop" "$only_worktree" <<< "$census_paths"
    fi
  ) 2> "$repo_stderr"
  repo_rc=$?
  set -e
  { read -r found_unpushed only_seen budget_done; IFS= read -r state_repo_root; IFS= read -r budget_stop; } < "$repo_state"
  cat "$repo_stderr" >&2
  if [[ "$repo_rc" -ne 0 ]]; then
    repo_error=2
    reason="$(normalize_reason "$(cat "$repo_stderr")")"
    reason="exit $repo_rc: ${reason:-repository processing failed}"
    printf 'ERROR %s %s\n' "$repo" "$reason" | tee -a "$LOG_FILE" >&2
    python3 "$SCRIPT_DIR/lib/worktree-gc-state.py" add "$REPORT_JOURNAL" \
      "$(basename "$repo")" "$repo" "-" ERROR "$reason" ||
      printf 'ERROR report row failed: %s\n' "$repo" | tee -a "$LOG_FILE" >&2
  fi
  if [[ -n "$budget_stop" ]]; then
    budget_stop_repo="$state_repo_root"
    break
  fi
  budget_repos=$((budget_repos + 1))
done

if [[ "$budgeted" -eq 1 ]]; then
  if [[ -n "${budget_stop_repo:-}" ]]; then
    printf 'PARTIAL: %s/%s, resumes at %s\n' "$budget_done" "$budget_total" "${budget_stop:-$budget_stop_repo}" |
      tee -a "$LOG_FILE"
    if [[ "$apply" -eq 1 ]]; then
      if ! write_cursor "$budget_stop_repo" "$budget_stop"; then
        printf 'ERROR cannot write resume cursor %s\n' "$cursor_file" | tee -a "$LOG_FILE" >&2
        exit 2
      fi
    else
      printf 'List-only plan: resume cursor unchanged\n' | tee -a "$LOG_FILE"
    fi
    [[ "$repo_error" -eq 0 ]] || exit "$repo_error"
    exit 4
  elif [[ "$apply" -eq 1 ]]; then
    # The cycle reached the last worktree; the next run starts a new cycle.
    rm -f "$cursor_file"
  fi
fi

[[ "$repo_error" -eq 0 ]] || exit "$repo_error"

# A lane close pastes this row into its receipt; a silent no-op would hide a wrong path.
if [[ -n "$only_worktree" && "$only_seen" -eq 0 ]]; then
  emit_row "${repo_name:-unknown}" "$only_worktree" "-" "not-checked" "not-checked" \
    "KEEP-not-a-worktree" "not a linked worktree of its repository (main checkout or subdirectory)"
  exit 2
fi

if [[ "$found_unpushed" -ne 0 ]]; then
  # 3 means a completed scan with KEEP-unpushed; any repo error exits 2 above.
  exit 3
fi
