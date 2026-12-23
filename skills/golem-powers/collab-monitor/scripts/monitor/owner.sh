# shellcheck shell=bash
# Capture ownership before start detaches; foreground watches also reject PPID 1.
OWNER_PID=''
OWNER_STARTED=''
LEGACY_CMUX=0

set_owner_pid() {
  case "$1" in
    ''|0*|*[!0-9]*) die "invalid --owner-pid: $1" ;;
  esac
  OWNER_PID="$1"
}

agent_name() {
  local executable command_line
  executable="$(ps -p "$1" -o comm= 2>/dev/null || true)"
  command_line="$(ps -p "$1" -o command= 2>/dev/null || true)"
  command_line="${command_line%% *}"
  case "${executable##*/}:${command_line##*/}" in
    claude:*|*:claude) echo claude ;;
    codex:*|*:codex) echo codex ;;
  esac
}

initialize_owner() {
  local ancestor="$PPID" parent agent=''
  if [[ -z "$OWNER_PID" ]]; then
    OWNER_PID="$PPID"
    while [[ "$ancestor" -gt 1 ]]; do
      agent="$(agent_name "$ancestor")"
      if [[ -n "$agent" ]]; then
        OWNER_PID="$ancestor"
        break
      fi
      parent="$(ps -p "$ancestor" -o ppid= 2>/dev/null | tr -d '[:space:]')" || break
      case "$parent" in ''|*[!0-9]*) break ;; esac
      [[ "$parent" != "$ancestor" ]] || break
      ancestor="$parent"
    done
  else
    agent="$(agent_name "$OWNER_PID")"
  fi
  if [[ "$agent" == codex && "$LEGACY_CMUX" == 0 ]]; then
    die 'Codex seats do not poll a collab. Instead, delegate completions and watch_pull_request wake you.'
  fi
  read -r OWNER_STARTED <<< "$(ps -p "$OWNER_PID" -o lstart= 2>/dev/null || true)"
  [[ -n "$OWNER_STARTED" ]] || die "owner is not running: $OWNER_PID"
}

owner_alive() {
  local current_parent current_started owner_state
  kill -0 "$OWNER_PID" 2>/dev/null || return 1
  read -r owner_state current_started <<< "$(ps -p "$OWNER_PID" -o stat=,lstart= 2>/dev/null || true)"
  case "$owner_state" in ''|Z*) return 1 ;; esac
  [[ "$current_started" == "$OWNER_STARTED" ]] || return 1
  # Only the packaged managed producer intentionally detaches from its parent.
  if [[ "${COLLAB_MONITOR_MANAGED:-0}" != '1' ]]; then
    current_parent="$(ps -p "$$" -o ppid= 2>/dev/null | tr -d '[:space:]')"
    [[ -n "$current_parent" && "$current_parent" != '1' ]] || return 1
  fi
}

require_owner() {
  local helper
  for helper in "$SCRIPT_PATH" "$SCRIPT_DIR"/monitor/{options,state,locks,owner,run,lifecycle}.sh "$SCRIPT_DIR/monitor/routing.awk"; do
    [[ -f "$helper" && -r "$helper" ]] || {
      printf 'MONITOR-EXIT reason=script-missing path=%s\n' "$helper" >&2
      exit 0
    }
  done
  owner_alive || exit 0
}
