# One label per shell (or subshell). Claim before rendering the shared
# candidate and hold through bootstrap or rollback, including early exits.
lock_install() {
    local agents="$HOME/Library/LaunchAgents"
    install_lock="$agents/$1.plist.install-lock"
    mkdir -p "$agents"
    if ! mkdir -m 700 "$install_lock"; then
        echo "ERROR: cannot lock $install_lock; check whether another install holds $1" >&2
        return 1
    fi
    trap 'rmdir "$install_lock"' EXIT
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
unload_idle() {
  local summary idle=0 attempt=0 deadline=$((SECONDS + 120))
  while summary=$(job_summary "$1" 2>/dev/null); do
    # A timer can fire between the idle observation and the final presence
    # check. Inspect both states and keep one deadline across transitions.
    if ! grep -qx 'state = running' <<< "$summary"; then
      if (( ! idle )); then
        idle=1
        continue
      fi
      bootout_and_wait "$1"
      return
    fi
    idle=0
    if (( attempt >= 120 || SECONDS >= deadline )); then
      echo "ERROR: $1 still running after 120 seconds, leaving it loaded. Retained $candidate${backup:+ and $backup}" >&2
      return 1
    fi
    sleep 1
    attempt=$((attempt + 1))
  done
  # As in unload_label, a missing service needs no bootout.
  return 0
}
unload_for_install() {
  local label=$1 installed=$2 candidate=$3 backup=${4:-} kind
  # Only wait for finite jobs. The installed definition controls the current run.
  if [[ -f "$installed" ]] && plutil -lint "$installed" >/dev/null 2>&1; then
    kind=$(plutil -type KeepAlive "$installed" 2>/dev/null || true)
    if [[ $kind == dictionary ]] || [[ $kind == bool && $(plutil -extract KeepAlive raw -o - "$installed") == true ]]; then
      unload_label "$label"
    else
      unload_idle "$label"
    fi
  else
    unload_label "$label"
  fi
}
