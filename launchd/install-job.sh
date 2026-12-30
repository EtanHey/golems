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
domain="gui/$(id -u)"
activate_candidate "$label" "$installed" "${2:-}"
if [[ ${2:-} == --skip-launchctl ]]; then exit 0; fi
if [[ $label == com.golems.disk-keeper ]]; then  # it replaced this job, whose script is gone (install.sh: RETIRED)
  unload_label com.golems.disk-guard
  old_job="$HOME/Library/LaunchAgents/com.golems.disk-guard.plist"
  if [[ -f "$old_job" ]]; then rm "$old_job"; fi
fi
echo "label = $label"
job_summary "$label"
