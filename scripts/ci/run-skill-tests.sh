#!/usr/bin/env bash
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
PYTHON_BIN="${PYTHON_BIN:-python3}"
# Read the shard once and keep it from pytest and every test's child processes:
# a test that runs this script again must not inherit the CI shard.
SHARD="${RUN_SKILL_TESTS_SHARD:-}"
pr="${RUN_SKILL_TESTS_PR:-false}"
unset RUN_SKILL_TESTS_SHARD RUN_SKILL_TESTS_PR

cd "$ROOT"

PYTEST_SUITES=()
while IFS= read -r -d '' suite; do
  if find "$suite" -maxdepth 1 -type f -name 'test*.py' -print -quit | grep -q .; then
    PYTEST_SUITES+=("$suite")
  fi
done < <(
  # __tests__ dirs hold pytest suites too (weave, cursor-workflows,
  # convention-audit); ones with no test*.py are dropped by the check above.
  # _archive/ is retired code and is not collected.
  find skills/golem-powers -path 'skills/golem-powers/_archive' -prune -o -type d \
    \( -path '*/tests' -o -path '*/hooks/tests' -o -path '*/checks/tests' -o -name '__tests__' \) \
    -print0 \
    | sort -z
  # The repo's own Python tests, including this runner's.
  printf '%s\0' scripts/tests
)

# Gate eval suites (evals/run_suite.py): contract tables for the hook gates.
# GO-5: no CI job ran them, so a contract change drifted silently (#223).
EVAL_SUITES=()
while IFS= read -r -d '' suite; do
  EVAL_SUITES+=("$suite")
done < <(
  find skills/golem-powers -path 'skills/golem-powers/_archive' -prune -o \
    -type f \( -path '*/evals/run_suite.py' -o \
      -path '*/collab-monitor/evals/route-contract.py' -o \
      -path '*/collab-monitor/evals/owner-exit.py' -o \
      -path '*/collab-monitor/evals/state-hygiene.py' -o \
      -path '*/collab-monitor/evals/monitor-howto.py' \) -print0 | sort -z
  # Stdlib test scripts at scripts/ top level (exit 0 = pass) run the same
  # way as the gate suites.
  find scripts -maxdepth 1 -name 'test_*.py' -type f -print0 | sort -z
)

if [[ "${RUN_SKILL_TESTS_LIST_ONLY:-}" == "1" ]]; then
  printf '%s\n' "${PYTEST_SUITES[@]}"
  printf '%s\n' "${EVAL_SUITES[@]}"
  exit 0
fi

if [[ "${#PYTEST_SUITES[@]}" -eq 0 ]]; then
  echo "No Python skill test suites found under skills/golem-powers." >&2
  exit 1
fi

printf 'Running %d golem-powers Python skill test suite(s):\n' "${#PYTEST_SUITES[@]}"
printf '  %s\n' "${PYTEST_SUITES[@]}"

# RUN_SKILL_TESTS_SHARD=K/N runs shard K of N (1-based), for CI jobs side by side.
# Test files come from pytest's own collection over the full suite list, and test file
# i and eval suite i belong to the shard with i % N == K - 1 before PR-only exclusions.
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
  for i in "${!ALL_FILES[@]}"; do
    (( i % shard_count == shard_index )) || continue
    # Keep the original shard positions. On PRs these files run in the required
    # script jobs. Nightly and local runs still exercise them in shared workers.
    if [[ "$pr" == true ]]; then
      case "${ALL_FILES[$i]}" in
        scripts/tests/test_codex_policy_hook.py|scripts/tests/test_guarded_remove.py|\
        scripts/tests/test_guarded_remove_work_copy.py|scripts/tests/test_installed_skill_parity.py|\
        scripts/tests/test_merge_gate.py|scripts/tests/test_merge_required.py|\
        scripts/tests/test_pr_watch.py|scripts/tests/test_scheduled_task_gates.py) continue ;;
      esac
    fi
    SHARD_FILES+=("${ALL_FILES[$i]}")
  done
  SHARD_EVALS=()
  for i in "${!EVAL_SUITES[@]}"; do
    if (( i % shard_count == shard_index )); then SHARD_EVALS+=("${EVAL_SUITES[$i]}"); fi
  done
  if [[ "${#SHARD_FILES[@]}" -eq 0 && "${#SHARD_EVALS[@]}" -eq 0 ]]; then
    echo "shard $SHARD has no test files and no eval suites" >&2
    exit 2
  fi
  printf 'Shard %s: %d of %d test files, %d of %d eval suites\n' "$SHARD" \
    "${#SHARD_FILES[@]}" "${#ALL_FILES[@]}" "${#SHARD_EVALS[@]}" "${#EVAL_SUITES[@]}"
  printf '  %s\n' ${SHARD_FILES[@]+"${SHARD_FILES[@]}"}
  if [[ "${#SHARD_FILES[@]}" -gt 0 ]]; then
    "$PYTHON_BIN" -m pytest "${SHARD_FILES[@]}" -q -n 4
  fi
  EVAL_SUITES=(${SHARD_EVALS[@]+"${SHARD_EVALS[@]}"})
else
  "$PYTHON_BIN" -m pytest "${PYTEST_SUITES[@]}" -q -n 4
fi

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
