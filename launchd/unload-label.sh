# One label per shell (or subshell). Claim before rendering the shared
# candidate and hold through bootstrap or rollback, including early exits.
lock_install() {
    local agents="$HOME/Library/LaunchAgents"
    install_lock="$agents/$1.plist.install-lock"
    mkdir -p "$agents"
    install_owner=$(exec "${NODE_BIN:-node}" "$(dirname "${BASH_SOURCE[0]}")/install-lock.mjs" "$agents/$1.plist") || return 1
    [[ -n "$install_owner" && -d "$install_owner" ]] || return 1
    trap 'rmdir "$install_owner" && rmdir "$install_lock"' EXIT
}

# Shared launchd departure barrier. Caller supplies domain.
unload_label() {
    if launchctl print "$domain/$1" >/dev/null 2>&1; then
        bootout_and_wait "$1"
    fi
}
bootout_and_wait() {
    local label="$1" attempt
    echo "  Unloading existing $label..."
    launchctl bootout "$domain/$label" 2>/dev/null || true
    # bootout can return before launchd finishes removing the service.
    for ((attempt = 0; attempt < 25; attempt++)); do
        if ! launchctl print "$domain/$label" >/dev/null 2>&1; then
            break
        fi
        sleep 0.2
    done
    if launchctl print "$domain/$label" >/dev/null 2>&1; then
        echo "ERROR: $label still loaded after bootout" >&2
        return 1
    fi
}

# Read only service fields, never nested dictionaries such as the environment.
job_summary() {
  launchctl print "$domain/$1" | awk '
    NR == 1 && / = \{$/ { next }
    / =>? \{$/ { depth++; next }
    /^[[:space:]]*\}$/ { depth--; next }
    !depth && /^[[:space:]]*(state|last exit code|program) = / {
      sub(/^[[:space:]]*/, ""); print
    }'
}
# The installed definition, not the candidate, controls the current run.
finite_job() {
  local label=$1 installed=$2 kind
  [[ -f "$installed" ]] && plutil -lint "$installed" >/dev/null 2>&1 || return 1
  kind=$(plutil -type KeepAlive "$installed" 2>/dev/null || true)
  if [[ $kind == dictionary ]] || [[ $kind == bool && $(plutil -extract KeepAlive raw -o - "$installed") == true ]]; then
    return 1
  fi
  # The on-demand server and the original watcher can run indefinitely
  # without KeepAlive. Still protect an installed timer under either label.
  case "$label" in
    com.golems.comfyui|com.golems.stream-watcher)
      plutil -type StartInterval "$installed" >/dev/null 2>&1 ||
        plutil -type StartCalendarInterval "$installed" >/dev/null 2>&1 ;;
    *) return 0 ;;
  esac
}

# Report only whether we must boot out (and, on failure, restore) a loaded job.
install_state() {
  local label=$1 installed=$2 candidate=$3 backup=$4 finite=0
  local summary idle=0 attempt=0 deadline=$((SECONDS + 120))
  if finite_job "$label" "$installed"; then finite=1; fi
  while summary=$(job_summary "$label" 2>/dev/null); do
    if (( ! finite )); then echo loaded; return; fi
    # A timer can fire between the idle observation and the final presence
    # check. Inspect both states and keep one deadline across transitions.
    if ! grep -qx 'state = running' <<< "$summary"; then
      if (( ! idle )); then
        idle=1
        continue
      fi
      echo loaded
      return
    fi
    idle=0
    if (( attempt >= 120 || SECONDS >= deadline )); then
      echo "ERROR: $label still running after 120 seconds, leaving it loaded. Retained $candidate${backup:+ and $backup}" >&2
      return 1
    fi
    sleep 1 || return 1
    attempt=$((attempt + 1))
  done
  echo absent
}

# Call with the label lock held and the candidate already verified. Wrappers
# are never overwritten, so retaining the old plist also preserves its target.
activate_candidate() {
  local label=$1 installed=$2 candidate="$2.candidate" backup="" previous
  if [[ -L "$installed" || ( -e "$installed" && ! -f "$installed" ) ]]; then
    echo "ERROR: refusing non-regular installed plist: $installed" >&2
    return 1
  fi
  if [[ -f "$installed" ]]; then
    backup=$(mktemp "$installed.prev.XXXXXX")
    cp -p "$installed" "$backup"
  fi
  if [[ ${3:-} == --skip-launchctl ]]; then
    mv "$candidate" "$installed"
    [[ -z "$backup" ]] || echo "Activation skipped; previous plist retained: $backup"
    return 0
  fi

  previous=$(install_state "$label" "$installed" "$candidate" "$backup")
  if [[ $previous == loaded ]]; then bootout_and_wait "$label"; fi
  if ! mv "$candidate" "$installed"; then
    echo "ERROR: Failed to publish $label; restoring previous definition" >&2
  elif launchctl bootstrap "$domain" "$installed"; then
    [[ -z "$backup" ]] || rm "$backup"
    return 0
  else
    echo "ERROR: Failed to bootstrap $label in $domain; restoring previous definition" >&2
    # A failed bootstrap may still have registered a job.
    if ! unload_label "$label"; then
      echo "ERROR: could not unload failed job; previous plist retained: $backup" >&2
      return 1
    fi
    if [[ -z "$backup" ]]; then
      mv "$installed" "$candidate"
      echo "No previous plist; failed candidate retained: $candidate" >&2
      return 1
    fi
    cp -p "$backup" "$installed"
  fi
  if [[ $previous == loaded && -n "$backup" ]]; then
    if ! launchctl bootstrap "$domain" "$installed"; then
      echo "ERROR: rollback bootstrap failed; previous plist retained: $backup" >&2
    else
      echo "Restored previous job; backup retained: $backup" >&2
    fi
  fi
  return 1
}
