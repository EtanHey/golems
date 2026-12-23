#!/usr/bin/env bash
set -euo pipefail
monitor="$(cd "$(dirname "$0")/../scripts" && pwd)/collab-monitor.sh"
root="$(mktemp -d "${TMPDIR:-/tmp}/owner.XXXXXXXX")"
export MONITOR_STATE_DIR="$root/state" POLL_SECONDS=1
trap '/bin/bash "$monitor" stop @fixture >/dev/null 2>&1 || true; rm -rf "$root"' EXIT
touch "$root/board"
named_shell() (
  local name="$1"
  shift
  exec -a "$name" /bin/bash "$@"
)

# Keep the named shell alive above the monitor, even with another agent outside it.
as_agent() {
  named_shell "$1" -c '/bin/bash "$@"; exit $?' sh "$monitor" "${@:2}"
}

refused() {
  if as_agent codex "$@" >"$root/result" 2>&1; then
    cat "$root/result" >&2
    echo "unexpected success: $*" >&2
    exit 1
  fi
  grep -q 'Codex seats.*delegate completions.*watch_pull_request' "$root/result" || {
    cat "$root/result" >&2
    exit 1
  }
  [[ ! -e "$MONITOR_STATE_DIR" ]]
}

refused start @fixture "$root/board"
refused run --once @fixture "$root/board"
refused follow @fixture
named_shell codex -c '
  /bin/bash "$1" run --once --owner-pid "$$" @fixture "$2"; exit $?
' sh "$monitor" "$root/board" >"$root/result" 2>&1 && exit 1
grep -q 'Codex seats' "$root/result"
[[ ! -e "$MONITOR_STATE_DIR" ]]

as_agent claude run --once @fixture "$root/board"
as_agent codex run --owner-pid "$$" --once @fixture "$root/board"
as_agent codex run --once --legacy-cmux @fixture "$root/board"

# Model a terminal with no agent above it and an unavailable parent lookup.
mkdir "$root/bin"
cat > "$root/bin/ps" <<'SH'
#!/bin/bash
if [[ "$4" == ppid= && "$2" == "$TERMINAL_PID" ]]; then
  [[ "${LOOKUP_FAIL:-0}" == 0 ]] || exit 1
  echo 1
  exit 0
fi
exec /bin/ps "$@"
SH
chmod +x "$root/bin/ps"
TERMINAL_PID="$$" PATH="$root/bin:$PATH" /bin/bash "$monitor" run --once @fixture "$root/board"
LOOKUP_FAIL=1 TERMINAL_PID="$$" PATH="$root/bin:$PATH" /bin/bash "$monitor" run --once @fixture "$root/board"

# An allowed follower must reach the normal missing-producer check.
as_agent codex follow --legacy-cmux @missing >"$root/result" 2>&1 && exit 1
grep -q NOT_RUNNING "$root/result"

# A legacy owner stays alive while separate Codex commands inspect and stop the producer.
named_shell codex -e -c '
  /bin/bash "$1" start --legacy-cmux @fixture "$2"
  /bin/bash "$1" status @fixture
  /bin/bash "$1" stop @fixture
' sh "$monitor" "$root/board"
echo 'PASS Codex ownership guard'
