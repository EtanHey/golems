#!/usr/bin/env bash
set -euo pipefail
SECONDS=0

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
PYTHON_BIN="${PYTHON_BIN:-python3}"
# Read the shard once and keep it from pytest and every test's child processes:
# a test that runs this script again must not inherit the CI shard.
SHARD="${RUN_SKILL_TESTS_SHARD:-}"
pr="${RUN_SKILL_TESTS_PR:-true}"
unset RUN_SKILL_TESTS_SHARD RUN_SKILL_TESTS_PR

cd "$ROOT"

roots=(skills/golem-powers)
include_scripts=1
if [[ "${RUN_SKILL_TESTS_LIST_ONLY:-}" == 1 && $# -gt 0 ]]; then
  include_scripts=0
  roots=()
  for name in "$@"; do
    case "$name" in ''|.|..|*/*|_archive) continue ;; esac
    dir="skills/golem-powers/$name"
    if [[ -d "$dir" && ! -L "$dir" ]]; then roots+=("$dir"); fi
  done
  if [[ ${#roots[@]} -eq 0 ]]; then exit 0; fi
fi

PYTEST_SUITES=()
while IFS= read -r -d '' suite; do
  if find "$suite" -maxdepth 1 -type f -name 'test*.py' -print -quit | grep -q .; then
    PYTEST_SUITES+=("$suite")
  fi
done < <(
  # __tests__ dirs hold pytest suites too (weave, cursor-workflows,
  # convention-audit); ones with no test*.py are dropped by the check above.
  # _archive/ is retired code and is not collected.
  find "${roots[@]}" -path 'skills/golem-powers/_archive' -prune -o -type d \
    \( -path '*/tests' -o -path '*/hooks/tests' -o -path '*/checks/tests' -o -name '__tests__' \) \
    -print0 \
    | sort -z
  # The repo's own Python tests, including this runner's.
  if (( include_scripts )); then printf '%s\0' scripts/tests; fi
)

# Gate eval suites (evals/run_suite.py): contract tables for the hook gates.
# GO-5: no CI job ran them, so a contract change drifted silently (#223).
EVAL_SUITES=()
while IFS= read -r -d '' suite; do
  EVAL_SUITES+=("$suite")
done < <(
  find "${roots[@]}" -path 'skills/golem-powers/_archive' -prune -o \
    -type f \( -path '*/evals/run_suite.py' -o \
      -path '*/collab-monitor/evals/route-contract.py' -o \
      -path '*/collab-monitor/evals/owner-exit.py' -o \
      -path '*/collab-monitor/evals/state-hygiene.py' -o \
      -path '*/collab-monitor/evals/monitor-howto.py' \) -print0 | sort -z
  # Stdlib test scripts at scripts/ top level (exit 0 = pass) run the same
  # way as the gate suites.
  if (( include_scripts )); then
    find scripts -maxdepth 1 -name 'test_*.py' -type f -print0 | sort -z
  fi
)

if [[ "${RUN_SKILL_TESTS_LIST_ONLY:-}" == "1" ]]; then
  if (( ${#PYTEST_SUITES[@]} )); then printf '%s\n' "${PYTEST_SUITES[@]}"; fi
  if (( ${#EVAL_SUITES[@]} )); then printf '%s\n' "${EVAL_SUITES[@]}"; fi
  exit 0
fi

if [[ "${#PYTEST_SUITES[@]}" -eq 0 ]]; then
  echo "No Python skill test suites found under skills/golem-powers." >&2
  exit 1
fi

printf 'Running %d golem-powers Python skill test suite(s):\n' "${#PYTEST_SUITES[@]}"
printf '  %s\n' "${PYTEST_SUITES[@]}"

# RUN_SKILL_TESTS_SHARD=K/N runs shard K of N (1-based), for CI jobs side by side.
# Always collect the full list. PRs balance files and evals by estimated time.
if [[ -n "${SHARD}" ]]; then
  if [[ ! "$SHARD" =~ ^([1-9][0-9]*)/([1-9][0-9]*)$ ]] ||
     (( BASH_REMATCH[1] > BASH_REMATCH[2] )); then
    echo "RUN_SKILL_TESTS_SHARD must be K/N with 1 <= K <= N, got '$SHARD'" >&2
    exit 2
  fi
  shard_index=$((BASH_REMATCH[1] - 1))
  shard_count=${BASH_REMATCH[2]}
  if ! collected="$("$PYTHON_BIN" -m pytest "${PYTEST_SUITES[@]}" -q --collect-only -p no:cacheprovider)"; then
    printf '%s\n' "$collected"
    echo "pytest collection failed" >&2
    exit 1
  fi
  ALL_FILES=()
  while IFS= read -r file; do
    ALL_FILES+=("$file")
  done < <(printf '%s\n' "$collected" | awk -F'::' '/::/ && $1 ~ /\.py$/ && !seen[$1]++ { print $1 }')
  if [[ "${#ALL_FILES[@]}" -eq 0 ]]; then
    echo "pytest collected no test files" >&2
    exit 1
  fi
  SHARD_FILES=()
  SHARD_EVALS=()
  if [[ "$pr" == true && "${GITHUB_ACTIONS:-}" == true && "${GITHUB_EVENT_NAME:-}" == pull_request ]]; then
    selected="$(printf '%s\n' "$collected" | node scripts/ci/pr-pytest-shard.mjs "$shard_index" "$shard_count" \
      ${EVAL_SUITES[@]+"${EVAL_SUITES[@]}"})"
    while IFS= read -r file; do
      case "$file" in
        eval:*) SHARD_EVALS+=("${file#eval:}") ;;
        ?*) SHARD_FILES+=("$file") ;;
      esac
    done <<< "$selected"
  else
    for i in "${!ALL_FILES[@]}"; do
      if (( i % shard_count == shard_index )); then SHARD_FILES+=("${ALL_FILES[$i]}"); fi
    done
    for i in "${!EVAL_SUITES[@]}"; do
      if (( i % shard_count == shard_index )); then SHARD_EVALS+=("${EVAL_SUITES[$i]}"); fi
    done
  fi
  if [[ "${#SHARD_FILES[@]}" -eq 0 && "${#SHARD_EVALS[@]}" -eq 0 ]]; then
    echo "shard $SHARD has no test files and no eval suites" >&2
    exit 2
  fi
  printf 'Shard %s: %d of %d test files, %d of %d eval suites\n' "$SHARD" \
    "${#SHARD_FILES[@]}" "${#ALL_FILES[@]}" "${#SHARD_EVALS[@]}" "${#EVAL_SUITES[@]}"
  printf '  %s\n' ${SHARD_FILES[@]+"${SHARD_FILES[@]}"}
  exec python3 scripts/ci/run-skill-shard.py "$PYTHON_BIN" "$SHARD" "$SECONDS" "${#SHARD_FILES[@]}" \
    ${SHARD_FILES[@]+"${SHARD_FILES[@]}"} ${SHARD_EVALS[@]+"${SHARD_EVALS[@]}"}
fi

"$PYTHON_BIN" -m pytest "${PYTEST_SUITES[@]}" -q -n 4 --durations=25 --durations-min=3

eval_failures=0
for suite in ${EVAL_SUITES[@]+"${EVAL_SUITES[@]}"}; do
  printf '\n== %s\n' "$suite"
  if output="$("$PYTHON_BIN" "$suite" 2>&1)"; then
    printf '%s\n' "$output" | tail -1
  else
    printf '%s\n' "$output"
    eval_failures=$((eval_failures + 1))
  fi
done
if [[ "$eval_failures" -ne 0 ]]; then
  echo "Gate eval suites failing: $eval_failures" >&2
  exit 1
fi
