# The driver also supplies the original serial guard for an exact comparison.
check_history_cache() (
  set -euo pipefail
  repo=$(new_repo "entry reuse")
  bin="$suite_root/cache-bin"
  mkdir "$bin"
  printf '%s\n' '#!/bin/bash' 'echo 1' > "$bin/getconf"
  printf '%s\n' '#!/bin/bash' '
    set -eu
    if [[ ${3:-} == update-index && $GIT_INDEX_FILE == */delta.index ]]; then
      "$REAL_GIT" "$@"
      "$REAL_GIT" -C "$2" ls-files -s >> "$TRACE.paths"
      exit
    fi
    if [[ ${3:-} == read-tree && $GIT_INDEX_FILE == */history-2.index ]]; then
      prefix="${GIT_INDEX_FILE%/*}/history-1"
      case "$FAULT" in
        missing) mv "$prefix.raw" "$prefix.saved" ;;
        truncated) : > "$prefix.raw" ;;
        wrong) printf "wrong\n" > "$prefix.seal" ;;
      esac
    fi
    exec "$REAL_GIT" "$@"
  ' > "$bin/git"
  chmod +x "$bin/getconf" "$bin/git"
  cd "$repo"
  manifest=scripts/publish-boundary-known-violations.sha256
  save_tree() {
    git add -A
    git commit -qm "$1"
    if [[ $2 == bad ]]; then git rev-parse HEAD >> "$suite_root/expected"; fi
  }
  printf '%064d\n' 0 > "$manifest"
  save_tree base clean
  base=$(git rev-parse HEAD)
  marker() { printf '%s%s\n' 'raw type:' 'user'; }
  marker > "with spaces"
  save_tree added bad
  printf 'ignored\n' > .publish-boundary-allow
  marker > ignored
  save_tree inherited bad
  git config core.filemode true
  chmod +x "with spaces"
  save_tree executable bad
  printf '%064d\n' 1 > "$manifest"
  save_tree manifest bad
  mv "with spaces" ':odd[*]'
  save_tree moved bad
  git --literal-pathspecs rm -q -- ':odd[*]'
  save_tree removed clean
  marker > "with spaces"
  save_tree returned bad
  git rm -q "with spaces"
  save_tree deleted clean
  main=$(git symbolic-ref --short HEAD)
  git checkout -qb topic
  marker > side
  save_tree side bad
  git checkout -q "$main"
  git update-index --add --cacheinfo "160000,$base,component"
  git commit -qm gitlink
  git merge -q --no-ff topic -m merge
  git rev-parse HEAD >> "$suite_root/expected"
  git rm -q side
  mkdir -p packages/jobs/src
  touch packages/jobs/src/mcp-server.ts
  save_tree relocated bad
  git rm -q packages/jobs/src/mcp-server.ts
  touch $'line\nbreak'
  save_tree newline clean
  git rm -q "$manifest"
  save_tree absent bad
  printf '%064d\n' 2 > "$manifest"
  save_tree restored clean
  # A second root exercises history enumeration without a first parent.
  root=$(git commit-tree HEAD^{tree} -m independent)
  git merge -q --allow-unrelated-histories "$root" -m joined
  run_history() {
    rc=0
    env -i PATH="$bin:$PATH" REAL_GIT="$(command -v git)" TMPDIR="$suite_root" \
      TRACE="$suite_root/trace" FAULT="${5:-}" PUBLISH_BOUNDARY_ROOT="$repo" \
      PUBLISH_BOUNDARY_HISTORY_MODE=ratchet PUBLISH_BOUNDARY_HISTORY_BASE="$base" \
      PUBLISH_BOUNDARY_HISTORY_SHARD_COUNT="$2" PUBLISH_BOUNDARY_HISTORY_SHARD_INDEX="$3" \
      PUBLISH_BOUNDARY_BASELINE_MANIFEST="$repo/$manifest" "$1" > "$4" 2>&1 || rc=$?
  }
  log="$suite_root/new"
  run_history "$guard" 1 0 "$log"
  [[ $rc == 1 ]] || exit 1
  sed -n 's/^commit \([0-9a-f]*\):$/\1/p' "$log" | sort > "$suite_root/actual"
  sort "$suite_root/expected" | diff -u - "$suite_root/actual"
  grep -Fq '[raw-session] :odd[*]' "$log"
  grep -Fq '[relocate-path] packages/jobs/src/mcp-server.ts' "$log"
  grep -Fq 'known-violation baseline is not tracked' "$log"
  [[ -s $suite_root/trace.paths ]] || exit 1
  grep -Eq '^100755 .*with spaces$' "$suite_root/trace.paths"
  grep -Eq '^160000 .*component$' "$suite_root/trace.paths"
  if grep -Fq README.md "$suite_root/trace.paths"; then exit 1; fi
  for fault in missing truncated wrong; do
    run_history "$guard" 1 0 "$suite_root/fault" "$fault"
    [[ $rc == 2 ]] || exit 1
    grep -Fq 'history carry failed' "$suite_root/fault"
  done
  if [[ -n ${SERIAL_GUARD:-} ]]; then
    for count in 1 3; do
      for ((i=0; i<count; i++)); do
        if (( count > 1 )); then run_history "$guard" "$count" "$i" "$log"; fi
        actual=$rc
        if (( count == 1 )); then actual=1; fi
        run_history "$SERIAL_GUARD" "$count" "$i" "$suite_root/old"
        [[ $actual == "$rc" ]] || exit 1
        sed '/^history scan:/d' "$log" | diff -u "$suite_root/old" -
      done
    done
  fi
)
check_history_cache
record_pass "history reuses unchanged entries and checks every tree"
