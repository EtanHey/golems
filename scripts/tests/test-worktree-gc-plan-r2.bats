#!/usr/bin/env bats
load lib/worktree-gc-fixtures
stub_partial_lsof() {
  mkdir -p "$TEST_ROOT/bin"
  printf '%s\n' '#!/usr/bin/env bash' 'case "$*" in *lstart=*) seq 1 20 | sed "s/$/ S start/" ;; *) seq 1 20 ;; esac' > "$TEST_ROOT/bin/ps"
  cat > "$TEST_ROOT/bin/lsof" <<'STUB'
#!/usr/bin/env bash
for i in $(seq 1 19); do printf 'p%s\nfcwd\nn/outside\n' "$i"; done
STUB
  chmod +x "$TEST_ROOT/bin/ps" "$TEST_ROOT/bin/lsof"
  export PATH="$TEST_ROOT/bin:$PATH"
}
@test "non-T3 plan keeps an unresolved steady process even at 95 percent coverage" {
  repo="$(make_fixture_repo cov)"; worktree="$(add_branch_worktree "$repo" target)"; stub_partial_lsof
  run env GC_SOURCE="${GC_R2_SOURCE:-$GC_SOURCE}" "$WORKTREE_GC" --prune-plan --idle-hours 0 --repo "$repo"
  [[ "$output" == *" · $worktree · "*"KEEP-undetermined"*"1 unresolved"* ]] || false
}
# A small machine (a CI runner has about 19 processes) must not lose the 90 percent
# rule to ps, which lists itself after every look; any other new process still counts.
stub_short_process_list() {
  mkdir -p "$TEST_ROOT/bin"
  cat > "$TEST_ROOT/bin/ps" <<STUB
#!/usr/bin/env bash
# Linux refuses a process list that ends in a comma; macOS accepts it.
case " \$*" in *,) exit 1 ;; *lstart=*) ;; *" pid= -u "*) seq 1 8; exit ;; *) exec "$(command -v ps)" "\$@" ;; esac
seq 1 8 | sed 's/\$/ S start/'
echo "\$\$ S own-\$\$"
$1
exit "\${PS_LIST_EXIT:-0}"
STUB
  printf '%s\n' '#!/usr/bin/env bash' 'for i in $(seq 1 8); do printf "p%s\nfcwd\nn/outside\n" "$i"; done' > "$TEST_ROOT/bin/lsof"
  chmod +x "$TEST_ROOT/bin/ps" "$TEST_ROOT/bin/lsof"
  export PATH="$TEST_ROOT/bin:$PATH"
}
@test "short process list is not held back by ps listing itself" {
  repo="$(make_fixture_repo short)"; worktree="$(add_branch_worktree "$repo" target)"; stub_short_process_list :
  run env GC_SOURCE="${GC_R2_SOURCE:-$GC_SOURCE}" "$WORKTREE_GC" --prune-plan --idle-hours 0 --repo "$repo"
  if [[ "$output" != *" · $worktree · "*" · REMOVE · "* ]]; then echo "$output"; return 1; fi
}
@test "short process list keeps the tree for a missed steady process" {
  repo="$(make_fixture_repo short2)"; worktree="$(add_branch_worktree "$repo" target)"; stub_short_process_list 'echo "99 S start"'
  run env GC_SOURCE="${GC_R2_SOURCE:-$GC_SOURCE}" "$WORKTREE_GC" --prune-plan --idle-hours 0 --repo "$repo"
  if [[ "$output" != *" · $worktree · "*"KEEP-undetermined"*"1 unresolved"* ]]; then echo "$output"; return 1; fi
}
@test "short process list retries a single arrival before allowing removal" {
  unset WORKTREE_GC_CMUX_REGISTRY
  repo="$(make_fixture_repo arrival)"; worktree="$(add_branch_worktree "$repo" target)"
  # Two ps lists per look. Only the first after-list has a ninth process.
  stub_short_process_list 'echo x >> "${0%/*}/lists"
if [ "$(wc -l < "${0%/*}/lists")" -eq 2 ]; then echo "99 S start"; fi'
  run env GC_SOURCE="${GC_R2_SOURCE:-$GC_SOURCE}" "$WORKTREE_GC" --prune-plan --idle-hours 0 --repo "$repo"
  [ "$status" -eq 0 ]
  [[ "$output" == *" · $worktree · "*" · REMOVE · "* ]] || false
  if [ "$(wc -l < "$TEST_ROOT/bin/lists")" -ne 4 ]; then
    echo "expected two looks for one arrival"
    return 1
  fi
}
# Prints "<parent> <child>": the child is dead and never collected, or alive.
start_unseen_child() {
  python3 -c '
import os, sys, time
child = os.fork()
if child == 0:
    if sys.argv[1] == "dead":
        os._exit(0)
    time.sleep(60)
    os._exit(0)
print(os.getpid(), child, flush=True)
time.sleep(60)' "$1" > "$TEST_ROOT/unseen" 3>&- 2>/dev/null &
  for _ in $(seq 1 100); do [[ -s "$TEST_ROOT/unseen" ]] && break; sleep 0.1; done
  read -r unseen_parent unseen_child < "$TEST_ROOT/unseen"
  sleep 0.2
}
@test "short process list: a dead process its parent never collected does not keep the tree" {
  repo="$(make_fixture_repo dead)"; worktree="$(add_branch_worktree "$repo" target)"; start_unseen_child dead
  stub_short_process_list "'$(command -v ps)' -o pid=,stat=,lstart= -p $unseen_child | sed \"s/ Z/ \${PS_DEAD_STATE:-Z}/\""
  run env PS_LIST_EXIT=1 GC_SOURCE="${GC_R2_SOURCE:-$GC_SOURCE}" "$WORKTREE_GC" --prune-plan --idle-hours 0 --repo "$repo"
  if [[ "$output" != *" · $worktree · "*"KEEP-undetermined"*"ps failed"* ]]; then kill "$unseen_parent"; echo "a list that failed: $output"; return 1; fi
  run env PS_DEAD_STATE=Zl GC_SOURCE="${GC_R2_SOURCE:-$GC_SOURCE}" "$WORKTREE_GC" --prune-plan --idle-hours 0 --repo "$repo"
  if [[ "$output" != *" · $worktree · "*"KEEP-undetermined"*"1 unresolved"*"not seen: "*"$unseen_child "* ]]; then kill "$unseen_parent"; echo "threads still at work: $output"; return 1; fi
  run env GC_SOURCE="${GC_R2_SOURCE:-$GC_SOURCE}" "$WORKTREE_GC" --prune-plan --idle-hours 0 --repo "$repo"
  kill "$unseen_parent"
  if [[ "$output" != *" · $worktree · "*" · REMOVE · "* ]]; then echo "$output"; return 1; fi
}
@test "short process list: a living process lsof never shows keeps the tree and is named" {
  repo="$(make_fixture_repo alive)"; worktree="$(add_branch_worktree "$repo" target)"; start_unseen_child alive
  stub_short_process_list "echo '$unseen_child S start'"
  run env GC_SOURCE="${GC_R2_SOURCE:-$GC_SOURCE}" "$WORKTREE_GC" --prune-plan --idle-hours 0 --repo "$repo"
  kill "$unseen_parent" "$unseen_child"
  if [[ "$output" != *" · $worktree · "*"KEEP-undetermined"*"1 unresolved"*"not seen: "*"$unseen_child "* ]]; then echo "$output"; return 1; fi
}
@test "short process list: a dead process collected right after the list does not keep the tree" {
  repo="$(make_fixture_repo gone)"; worktree="$(add_branch_worktree "$repo" target)"; stub_short_process_list 'echo "999999 Z start"'
  run env GC_SOURCE="${GC_R2_SOURCE:-$GC_SOURCE}" "$WORKTREE_GC" --prune-plan --idle-hours 0 --repo "$repo"
  if [[ "$output" != *" · $worktree · "*" · REMOVE · "* ]]; then echo "$output"; return 1; fi
}
@test "short process list: other new processes during each of four looks do not keep the tree" {
  repo="$(make_fixture_repo busy)"; worktree="$(add_branch_worktree "$repo" target)"
  # Two lists per look; each names two processes that no other list holds.
  stub_short_process_list 'echo x >> "${0%/*}/lists"; n=$(wc -l < "${0%/*}/lists")
[ "$n" -gt 8 ] || printf "%s S start\n" $((900000 + 2 * n)) $((900001 + 2 * n))'
  run env GC_SOURCE="${GC_R2_SOURCE:-$GC_SOURCE}" "$WORKTREE_GC" --prune-plan --idle-hours 0 --repo "$repo"
  if [[ "$output" != *" · $worktree · "*" · REMOVE · "* ]]; then echo "$output"; return 1; fi
  [ "$(wc -l < "$TEST_ROOT/bin/lists")" -eq 10 ]
}
@test "review repro: current plan REMOVE agrees with apply under partial full-file view" {
  repo="$(make_fixture_repo cov2)"; worktree="$(add_branch_worktree "$repo" target)"; stub_partial_lsof
  # Only the full-file snapshot is partial. Every cwd must now be seen.
  printf '%s\n' 'case "$*" in *"-d cwd"*) printf "p20\nfcwd\nn/outside\n" ;; esac' >> "$TEST_ROOT/bin/lsof"
  run env GC_SOURCE="${GC_R2_SOURCE:-$GC_SOURCE}" "$WORKTREE_GC" --prune-plan --idle-hours 0 --repo "$repo"
  [[ "$output" == *" · $worktree · "*" · REMOVE · "* ]] || false
  run env GC_SOURCE="${GC_R2_SOURCE:-$GC_SOURCE}" "$WORKTREE_GC" --apply --idle-hours 0 --repo "$repo"
  [[ "$output" == *REMOVED* ]] || false
  [ ! -e "$worktree" ]
}
@test "plan removes its per-run snapshot files after successful capture" {
  repo="$(make_fixture_repo cleanup)"; worktree="$(add_branch_worktree "$repo" target)"
  stub_partial_lsof
  printf '#!/usr/bin/env bash\nseq 1 19\n' > "$TEST_ROOT/bin/ps"
  run env GC_SOURCE="${GC_R2_SOURCE:-$GC_SOURCE}" "$WORKTREE_GC" --prune-plan --idle-hours 0 --repo "$repo"
  [ "$status" -eq 0 ]
  plan="$(printf '%s\n' "$output" | sed -n 's/^List-only plan TSV: //p')"
  [ -f "$plan" ]
  for suffix in t3.sqlite files.json symlinks.json; do
    [ ! -e "${plan%.plan.tsv}.$suffix" ] || return 1
  done
}
