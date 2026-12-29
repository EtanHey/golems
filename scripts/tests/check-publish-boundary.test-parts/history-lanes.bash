# Run the real guard with a Git shim that observes only history index creation.
check_history_lanes() {
  local repo bin base first last log rc
  repo=$(new_repo "history lanes")
  bin="$suite_root/bin"
  log="$suite_root/lanes.log"
  mkdir "$bin"
  printf '%064d\n' 0 > "$repo/scripts/publish-boundary-known-violations.sha256"
  git -C "$repo" add scripts
  git -C "$repo" commit -qm base
  base=$(git -C "$repo" rev-parse HEAD)
  setup_external_symlink "$repo"
  git -C "$repo" add outside-link
  git -C "$repo" commit -qm first
  first=$(git -C "$repo" rev-parse HEAD)
  git -C "$repo" rm -q outside-link
  git -C "$repo" commit -qm clean
  git -C "$repo" commit --allow-empty -qm between
  setup_external_symlink "$repo"
  git -C "$repo" add outside-link
  git -C "$repo" commit -qm last
  last=$(git -C "$repo" rev-parse HEAD)
  git -C "$repo" rm -q outside-link
  git -C "$repo" commit -qm tip

  printf '%s\n' '#!/bin/bash' 'echo "$CORES"' > "$bin/getconf"
  printf '%s\n' '#!/bin/bash' '
    set -eu
    if [[ ${3:-} == read-tree ]]; then
      index=${GIT_INDEX_FILE##*/}
      ordinal=${index#history-}
      lane=$(( (${ordinal%.index} - 1) % (CORES > 1 ? 2 : 1) ))
      step=$FAULT
      report_exit() {
        rc=$?
        if (( rc != 0 )); then
          echo "history shim: lane=$lane $index step=$step exit=$rc" >&2
        fi
      }
      trap report_exit EXIT
      trap "exit 129" HUP
      trap "exit 130" INT
      trap "exit 143" TERM
      case "$FAULT" in
        gate)
          # Only the first commit of each lane can satisfy the barrier.
          case "$index" in
            history-1.index) peer=history-2.index ;;
            history-2.index) peer=history-1.index ;;
            *) peer= ;;
          esac
          if [[ -n $peer ]]; then
            step=announce
            : > "$BIN/$index"
            step=wait-for-$peer
            until [[ -f $BIN/$peer ]]; do
              (( SECONDS < 20 )) || exit 3
              sleep 0.05
            done
          fi ;;
        killed) kill -KILL "$PPID"; exit 3 ;;
        read-error) exit 3 ;;
        missing|duplicate)
          if [[ $GIT_INDEX_FILE == */history-2.index ]]; then
            result="${GIT_INDEX_FILE%/*}/history-1.result"
            if [[ $FAULT == missing ]]; then
              mv "$result" "$BIN/saved"
            else
              echo 0 >> "$result"
            fi
          fi ;;
      esac
      step=read-tree
      "$REAL_GIT" "$@"
      exit 0
    fi
    exec "$REAL_GIT" "$@"
  ' > "$bin/git"
  chmod +x "$bin/git" "$bin/getconf"

  history_case() {
    rc=0
    env -i PATH="$bin:$PATH" TMPDIR="$suite_root" BIN="$bin" REAL_GIT="$(command -v git)" \
      CORES="$1" FAULT="$2" PUBLISH_BOUNDARY_ROOT="$repo" \
      PUBLISH_BOUNDARY_BASELINE_MANIFEST="$repo/scripts/publish-boundary-known-violations.sha256" \
      PUBLISH_BOUNDARY_HISTORY_MODE=ratchet PUBLISH_BOUNDARY_HISTORY_BASE="$3" \
      "$guard" > "$log" 2>&1 || rc=$?
  }
  history_case 8 gate "$base"
  if [[ $rc == 1 && -f $bin/history-1.index && -f $bin/history-2.index ]] &&
    grep -Eq '^history scan: commits=5 lanes=2 elapsed=[0-9]+s$' "$log" &&
    [[ $(grep '^commit ' "$log") == "$(printf 'commit %s:\n' "$first" "$last")" ]] &&
    grep -Fq "[history-ratchet] $first" "$log" && grep -Fq "[history-ratchet] $last" "$log"; then
    record_pass "overlapping scans report both transient violations in order"
  else
    record_fail "history overlap and ordered diagnostics" "$log"
  fi
  history_case 2 none "$last"
  if [[ $rc == 0 ]] && grep -Fq 'history scan: commits=1 lanes=1 ' "$log"; then
    record_pass "single history commit"
  else
    record_fail "single history commit" "$log"
  fi
  history_case 2 none HEAD~3
  if [[ $rc == 1 ]] && grep -Fq 'history scan: commits=3 lanes=2 ' "$log"; then
    record_pass "history respects the processor count"
  else
    record_fail "history processor count" "$log"
  fi
  local fault
  for fault in killed read-error missing duplicate; do
    history_case 1 "$fault" HEAD~2
    if [[ $rc == 2 ]] && grep -Fq 'configuration error:' "$log" &&
      { [[ $fault != read-error ]] || grep -Fxq 'history shim: lane=0 history-1.index step=read-error exit=3' "$log"; } &&
      { [[ $fault != killed ]] || grep -Fq 'history lane failed' "$log"; }; then
      record_pass "history fails closed on $fault"
    else
      record_fail "history $fault" "$log"
    fi
  done
}
check_history_lanes
