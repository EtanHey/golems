#!/bin/bash
# Explicit opt-in installer for adopted jobs and fleet templates; no batch activation.
set -euo pipefail
script_dir=$(cd "$(dirname "$0")" && pwd -P)
label=${1:?usage: install-job.sh com.golems.LABEL [--skip-launchctl]}
case "$label" in
  com.golems.actions-minutes|com.golems.stream-watcher|com.golems.stalker-live-guard|com.golems.comfyui|com.golems.worktree-gc|com.golems.marketplace-gc|com.golems.disk-keeper) source_plist="$script_dir/$label.plist" ;;
  com.golems.ratchet-inbox-relay) source_plist="$script_dir/../scripts/fleet/$label.plist.template" ;;
  *) echo 'Use the dedicated installer for this job' >&2; exit 2 ;;
esac
if [[ $label == com.golems.actions-minutes ]]; then
  # Owner host only. Never schedule a duplicate meter on the M1.
  [[ $(/usr/sbin/sysctl -n machdep.cpu.brand_string) == *M4* ]] || { echo 'Actions minutes installs only on the M4 owner Mac' >&2; exit 2; }
fi
[[ $# == 1 || ( $# == 2 && $2 == --skip-launchctl ) ]] || exit 2
if [[ $label == com.golems.disk-keeper ]]; then
  bash "$script_dir/check-disk-keeper.sh"
  mkdir -p "$HOME/.golems/fleet"  # its log directory
fi
installed="$HOME/Library/LaunchAgents/$label.plist"
source "$script_dir/unload-label.sh"
lock_install "$label"
candidate="$installed.candidate"
"$script_dir/render-plist.sh" "$source_plist" "$candidate"
# A job-apps.json job owned by this installer gets its signed app; the rest keep the named wrapper.
"${NODE_BIN:-$(command -v node)}" "$script_dir/job-app-program.mjs" "$candidate"
plutil -lint "$candidate"
# The wrapper helper never replaces an existing executable, so rollback needs
# only the previous plist; its old executable remains byte-for-byte intact.
backup=""
if [[ -L "$installed" || ( -e "$installed" && ! -f "$installed" ) ]]; then
  echo "ERROR: refusing non-regular installed plist: $installed" >&2
  exit 1
fi
if [[ -f "$installed" ]]; then
  backup=$(mktemp "$installed.prev.XXXXXX")
  cp -p "$installed" "$backup"
fi
if [[ ${2:-} == --skip-launchctl ]]; then
  mv "$candidate" "$installed"
  [[ -z "$backup" ]] || echo "Activation skipped; previous plist retained: $backup"
  exit 0
fi

domain="gui/$(id -u)"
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
  local summary attempt=0 deadline=$((SECONDS + 120))
  while summary=$(job_summary "$1" 2>/dev/null); do
    if ! grep -qx 'state = running' <<< "$summary"; then
      unload_label "$1"
      return
    fi
    if (( attempt >= 120 || SECONDS >= deadline )); then
      echo "ERROR: $1 still running after 120 seconds, leaving it loaded. Retained $candidate and $backup" >&2
      return 1
    fi
    sleep 1
    attempt=$((attempt + 1))
  done
  # As in unload_label, a missing service needs no bootout.
  return 0
}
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
mv "$candidate" "$installed"
if ! launchctl bootstrap "$domain" "$installed"; then
  echo "ERROR: bootstrap failed for $label; restoring previous definition" >&2
  # A failed bootstrap may still have registered a job: remove it before restore.
  if ! unload_label "$label"; then
    echo "ERROR: could not unload failed job; previous plist retained: $backup" >&2
    exit 1
  fi
  if [[ -n "$backup" ]]; then
    cp -p "$backup" "$installed"
    if ! launchctl bootstrap "$domain" "$installed"; then
      echo "ERROR: rollback bootstrap failed; previous plist retained: $backup" >&2
    else
      echo "Restored previous job; backup retained: $backup" >&2
    fi
  else
    mv "$installed" "$candidate"
    echo "No previous plist; failed candidate retained: $candidate" >&2
  fi
  exit 1
fi
[[ -z "$backup" ]] || rm "$backup"
if [[ $label == com.golems.disk-keeper ]]; then  # it replaced this job, whose script is gone (install.sh: RETIRED)
  unload_label com.golems.disk-guard
  old_job="$HOME/Library/LaunchAgents/com.golems.disk-guard.plist"
  if [[ -f "$old_job" ]]; then rm "$old_job"; fi
fi
echo "label = $label"
job_summary "$label"
