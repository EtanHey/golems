#!/usr/bin/env bash
# secret-scan.sh — the required "Secret Scanning" check, on the pinned
# TruffleHog v3 binary ($TRUFFLEHOG, default: trufflehog on PATH).
#
#   secret-scan.sh scan <event> <genesis> [<push-before>]
#       Scans this checkout's git history from the base that
#       boundary-history-base.sh picks (the Publish Boundary Guard's ratchet
#       base: pull_request → merge base with origin/master; push → before,
#       else genesis; schedule and workflow_dispatch → genesis) to HEAD.
#       push, schedule and workflow_dispatch also scan the working tree.
#   secret-scan.sh canary
#       Self-test. Plants runtime-generated AWS-key-shaped canaries in a
#       throwaway repo (at the root and under dist/, build/ and node_modules/)
#       and asserts the same scan functions, with the same flags, flag every one
#       offline in history and on disk, and that a clean tree passes. A missing, broken
#       or mis-invoked scanner, or a path exclude, fails here.
#
# Exit status: 0 clean, 1 findings, 2 tool error. A tool error is an exit
# status other than 0 or 183 (TruffleHog's --fail code), any error-level log
# line (a bad ref or an unreadable chunk still exits 0), unparseable output, or
# an exit status that disagrees with the findings printed.
#
# Findings print as GitHub annotations naming detector, file, line and commit,
# never the value: this is a public repo, and its Actions logs are public. The
# scanner's raw JSON and its logs stay in a private temp dir removed on exit; a
# tool error prints only the exit status and error count, because scanner logs
# can quote the content they failed on.
set -uo pipefail

script_dir=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd -P)
repo_root=$(cd "$script_dir/../.." && pwd -P)
TRUFFLEHOG=${TRUFFLEHOG:-trufflehog}

work=$(mktemp -d "${RUNNER_TEMP:-${TMPDIR:-/tmp}}/secret-scan.XXXXXX") || exit 2
trap 'rm -rf -- "$work"' EXIT

# History scans exclude no path: anything committed is public. The working-tree
# scan excludes only .git/ (git internals, which history covers; git refuses to
# track a .git path component, so no committed file can hide there). No
# vendored/generated-dir excludes: a tracked file under dist/ is as public as
# any other, and this job installs no dependencies, so its tree holds only the
# checkout. Written here, not kept as a committed file, because TruffleHog
# reads a blank line in it as a pattern that excludes everything.
printf '%s\n' '(^|/)\.git/' > "$work/tree-exclude-paths"

# Never test a match with its provider. Offline results are unverified, so
# keep that class in the same invocation, along with any unexpected states.
# shellcheck disable=SC2054
scan_flags=(--no-update --fail --json --no-verification --results=verified,unknown,unverified)
scanner_env=()
worst=0

note_status() { (( $1 > worst )) && worst=$1; return 0; }

# Check the scanner's raw count before applying any reviewed exceptions.
run_scanner() {
  local label=$1 out="$work/$1.jsonl" log="$work/$1.log" rc=0 errors count
  shift
  env ${scanner_env[@]+"${scanner_env[@]}"} "$TRUFFLEHOG" "$@" "${scan_flags[@]}" >"$out" 2>"$log" || rc=$?

  if [[ $rc != 0 && $rc != 183 ]]; then
    printf '::error::Secret Scanning (%s): TruffleHog exited %s. Its log is not printed (it can quote scanned content); rerun the pinned version locally to see it.\n' "$label" "$rc"
    return 2
  fi
  errors=$(jq -R -c 'fromjson? | select(type == "object" and .level == "error")' "$log" | grep -c . || true)
  if (( errors > 0 )); then
    printf '::error::Secret Scanning (%s): TruffleHog logged %s error(s), so the scan is incomplete. The log is not printed (it can quote scanned content); rerun the pinned version locally to see it.\n' "$label" "$errors"
    return 2
  fi
  if ! count=$(jq -s -e 'if all(.[]; type == "object" and has("DetectorName")) then length else error("not a finding") end' "$out" 2>/dev/null); then
    printf '::error::Secret Scanning (%s): TruffleHog printed output that is not findings JSON\n' "$label"
    return 2
  fi

  if [[ $rc == 0 && $count == 0 ]]; then
    return 0
  fi
  if [[ $rc == 183 && $count -gt 0 ]]; then
    return 1
  fi
  printf '::error::Secret Scanning (%s): TruffleHog exited %s but reported %s finding(s)\n' "$label" "$rc" "$count"
  return 2
}

# scan_history <label> <repo-dir> <base> <head>: commits in base..head.
scan_history() {
  local label=$1 repo=$2 base=$3 head=$4 ref
  for ref in "$base" "$head"; do
    if ! git -C "$repo" rev-parse --verify --quiet "$ref^{commit}" >/dev/null; then
      printf '::error::Secret Scanning (%s): %s is not a commit in %s\n' "$label" "$ref" "$repo"
      return 2
    fi
  done
  run_scanner "$label" git "file://$repo" --since-commit "$base" --branch "$head"
}

# scan_tree <label> <dir>: every file on disk under dir, except .git/.
scan_tree() {
  run_scanner "$1" filesystem "$2" --exclude-paths "$work/tree-exclude-paths"
}

cmd_scan() {
  local event=${1:?usage: secret-scan.sh scan <event> <genesis> [<push-before>]}
  local genesis=${2:?usage: secret-scan.sh scan <event> <genesis> [<push-before>]}
  local before=${3:-} base head status scope=incremental
  local reports=()
  if ! base=$(bash "$repo_root/scripts/ci/boundary-history-base.sh" "$event" "$genesis" "$before"); then
    printf '::error::Secret Scanning: no history base for %s\n' "$event"
    return 2
  fi
  head=$(git rev-parse --verify HEAD) || return 2
  if [[ $base == "$head" ]]; then
    printf 'Secret Scanning (history): HEAD is the base, no commits to scan\n'
  else
    printf 'Secret Scanning (history): %s..%s\n' "$base" "$head"
    status=0; scan_history history "$PWD" "$base" "$head" || status=$?; note_status "$status"
    reports+=("$work/history.jsonl")
  fi
  case $event in
    push | schedule | workflow_dispatch)
      status=0; scan_tree tree . || status=$?; note_status "$status"
      [[ $base == "$genesis" ]] && scope=full
      reports+=("$work/tree.jsonl") ;;
  esac
  (( worst < 2 )) || return 2
  # Compare exceptions against the union of history and tree, never the
  # canary. Only a complete scan can tell whether an exception is stale.
  status=0
  python3 "$script_dir/secret-scan-findings.py" "$scope" ${reports[@]+"${reports[@]}"} || status=$?
  case $status in 0|1) return "$status" ;; *) return 2 ;; esac
}

canary_files=(credentials dist/credentials build/credentials node_modules/canary-pkg/credentials)

# expect_canary <want-status> <tree-root-or-empty> <scan function and args...>:
# status 1 must flag exactly the four canary paths as distinct AWS findings;
# status 0 must flag nothing. Git reports repo-relative paths. Filesystem scans
# report absolute paths, so strip only the exact scanned-root prefix first.
expect_canary() {
  local want=$1 tree_root=$2 label=$4 status=0 file failed=0 count path
  shift 2
  "$@" || status=$?
  if [[ $status != "$want" ]]; then
    printf '::error::Secret Scanning canary (%s): want status %s, got %s\n' "$label" "$want" "$status"
    return 1
  fi
  [[ $want == 1 ]] || return 0
  # A verification attempt behind the closed proxy still finds the key,
  # but sets VerificationError. Only unverified results pass this control.
  if ! jq -se 'all(.[]; .Verified == false and (.VerificationError // "") == "")' \
      "$work/$label.jsonl" >/dev/null 2>&1; then
    printf '::error::Secret Scanning canary (%s): verification attempted or missing offline state\n' "$label"
    return 1
  fi
  jq -r 'select(.DetectorName == "AWS")
    | (.SourceMetadata.Data.Git // .SourceMetadata.Data.Filesystem // {}).file // ""' \
    "$work/$label.jsonl" > "$work/$label.aws-files" || return 1
  : > "$work/$label.relative-aws-files"
  while IFS= read -r path; do
    if [[ -z $tree_root ]]; then
      printf '%s\n' "$path"
    elif [[ $path == "$tree_root/"* ]]; then
      printf '%s\n' "${path#"$tree_root/"}"
    fi
  done < "$work/$label.aws-files" | LC_ALL=C sort -u > "$work/$label.relative-aws-files"
  count=$(wc -l < "$work/$label.relative-aws-files" | tr -d ' ')
  if [[ $count != "${#canary_files[@]}" ]]; then
    printf '::error::Secret Scanning canary (%s): want %s distinct AWS-flagged files, got %s\n' \
      "$label" "${#canary_files[@]}" "$count"
    failed=1
  fi
  for file in "${canary_files[@]}"; do
    if ! grep -Fxq -- "$file" "$work/$label.relative-aws-files"; then
      printf '::error::Secret Scanning canary (%s): %s was not flagged\n' "$label" "$file"
      failed=1
    fi
  done
  while IFS= read -r path; do
    if [[ ! " ${canary_files[*]} " == *" $path "* ]]; then
      printf '::error::Secret Scanning canary (%s): unexpected AWS-flagged path %s\n' "$label" "$path"
      failed=1
    fi
  done < "$work/$label.relative-aws-files"
  return "$failed"
}

# rotate_canary_alphabet <alphabet> <offset>: preserves length and entropy.
rotate_canary_alphabet() {
  local alphabet=$1 offset=$2
  printf '%s%s' "${alphabet:offset}" "${alphabet:0:offset}"
}

# write_canary <path> <ordinal>: a distinct AWS-key-shaped credential with
# entropy guaranteed above TruffleHog 3.97.9's ID (3.0) and secret (4.25)
# thresholds and IDs checked against its complete false-positive wordlists.
# The old random generator hit a wordlist term in about 0.097% of IDs and fell
# below entropy in about 0.019% of IDs and 0.004% of secrets. Fixed unique
# alphabets remove those probabilities; rotation keeps every pair distinct.
# Complete credential literals never exist in git and are never printed.
write_canary() {
  local target=$1 ordinal=$2 id_alphabet secret_alphabet id_suffix secret
  id_alphabet='B2C3D4E5''F6G7HJLM'
  secret_alphabet='ABCDEFGHIJKLMNOPQRST''uvwxyz0123456789/+UV'
  id_suffix=$(rotate_canary_alphabet "$id_alphabet" "$ordinal")
  secret=$(rotate_canary_alphabet "$secret_alphabet" "$ordinal")
  mkdir -p "$(dirname "$target")"
  printf '[default]\naws_access_key_id = %s\naws_secret_access_key = %s\n' \
    "AK""IA$id_suffix" "$secret" > "$target"
}

cmd_canary() {
  local repo="$work/canary-repo" clean="$work/canary-clean" base head file ordinal=0 failed=0
  mkdir -p "$repo" "$clean"
  git -C "$repo" init -q
  git -C "$repo" config user.name "Secret Scanning canary"
  git -C "$repo" config user.email "secret-scan-canary@example.com"
  printf 'secret scanning canary\n' | tee "$repo/README" > "$clean/README"
  git -C "$repo" add README && git -C "$repo" commit -q -m base || return 2
  base=$(git -C "$repo" rev-parse HEAD)
  # One per file: a scanner may report a repeated value once.
  for file in "${canary_files[@]}"; do
    write_canary "$repo/$file" "$ordinal"
    ordinal=$((ordinal + 1))
  done
  git -C "$repo" add -A && git -C "$repo" commit -q -m canary || return 2
  head=$(git -C "$repo" rev-parse HEAD)

  # Keep a closed proxy as a backstop if offline mode ever regresses.
  scanner_env=(HTTPS_PROXY=http://127.0.0.1:9 https_proxy=http://127.0.0.1:9
    HTTP_PROXY=http://127.0.0.1:9 http_proxy=http://127.0.0.1:9 NO_PROXY= no_proxy=)

  repo=$(cd "$repo" && pwd -P)
  clean=$(cd "$clean" && pwd -P)
  expect_canary 1 "" scan_history canary-history "$repo" "$base" "$head" || failed=1
  expect_canary 1 "$repo" scan_tree canary-tree "$repo" || failed=1
  expect_canary 0 "$clean" scan_tree canary-clean "$clean" || failed=1
  if (( failed )); then
    printf 'canary: FAIL (the scanner cannot be trusted to catch a leak)\n'
    return 1
  fi
  printf 'canary: PASS (all %s planted keys flagged in history and on disk; clean tree passes)\n' "${#canary_files[@]}"
}

case ${1:-} in
  scan) shift; cmd_scan "$@" ;;
  canary) cmd_canary ;;
  *) printf 'usage: secret-scan.sh scan <event> <genesis> [<push-before>] | canary\n' >&2; exit 2 ;;
esac
