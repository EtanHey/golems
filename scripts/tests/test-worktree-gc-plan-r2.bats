#!/usr/bin/env bats
load lib/worktree-gc-fixtures
stub_partial_lsof() {
  mkdir -p "$TEST_ROOT/bin"
  printf '%s\n' '#!/usr/bin/env bash' 'case "$*" in *lstart=*) seq 1 20 | sed "s/$/ start/" ;; *) seq 1 20 ;; esac' > "$TEST_ROOT/bin/ps"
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
seq 1 8 | sed 's/\$/ start/'
echo "\$\$ own-\$\$"
$1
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
@test "short process list keeps the tree for a new process other than ps" {
  repo="$(make_fixture_repo short2)"; worktree="$(add_branch_worktree "$repo" target)"; stub_short_process_list 'echo "99 start"'
  run env GC_SOURCE="${GC_R2_SOURCE:-$GC_SOURCE}" "$WORKTREE_GC" --prune-plan --idle-hours 0 --repo "$repo"
  if [[ "$output" != *" · $worktree · "*"KEEP-undetermined"*"1 unresolved"* ]]; then echo "$output"; return 1; fi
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
