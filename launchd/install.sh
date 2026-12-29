#!/bin/bash
# Install the golems launchd agents
#
# Usage: ./install.sh [--uninstall | --status]
# --status changes nothing: it names each job that is missing, not loaded or differs from this checkout, and each
# retired job that is still there (exit 1).

set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
LAUNCH_AGENTS="$HOME/Library/LaunchAgents"
NODE_BIN="$(command -v node)"

PLISTS=(
    "com.golems.worktree-gc.plist"
    "com.golems.marketplace-gc.plist"
    "com.golems.disk-keeper.plist"
)
RETIRED=("com.golemszikaron.briefing.plist" "com.golems.agent-browser-reap.plist" "com.golems.disk-guard.plist")

domain="gui/$(id -u)"

source "$SCRIPT_DIR/unload-label.sh"

remove_plists() {
    local plist label
    for plist in "$@"; do
        label="${plist%.plist}"
        unload_label "$label"
        if [[ -f "$LAUNCH_AGENTS/$plist" ]]; then
            echo "  Removing $plist..."
            rm "$LAUNCH_AGENTS/$plist"
        fi
    done
}

if [[ "${1:-}" == "--uninstall" ]]; then
    echo "🗑️  Uninstalling golems launchd agents..."

    "$NODE_BIN" "$SCRIPT_DIR/../scripts/install-google-drive-oauth-guard.mjs" uninstall

    remove_plists "${RETIRED[@]}" "${PLISTS[@]}"

    echo "✅ Uninstalled!"
    exit 0
fi

if [[ "${1:-}" == "--status" ]]; then
    rendered="$(mktemp -d)"
    trap '/bin/rm -r "$rendered"' EXIT
    problems=0
    for plist in "${PLISTS[@]}"; do
        "$SCRIPT_DIR/render-plist.sh" "$SCRIPT_DIR/$plist" "$rendered/$plist"
        "$NODE_BIN" "$SCRIPT_DIR/job-status.mjs" "${plist%.plist}" "$rendered/$plist" || problems=1
    done
    for plist in "${RETIRED[@]}"; do
        if [[ -e "$LAUNCH_AGENTS/$plist" ]] || launchctl print "$domain/${plist%.plist}" >/dev/null 2>&1; then
            echo "${plist%.plist}: retired, but still installed or loaded (install.sh removes it)"
            problems=1
        fi
    done
    exit "$problems"
fi

echo "🚀 Installing golems launchd agents..."

bash "$SCRIPT_DIR/check-disk-keeper.sh"

# Ensure the LaunchAgents directory and the disk keeper's log directory exist
mkdir -p "$LAUNCH_AGENTS" "$HOME/.golems/fleet"

"$NODE_BIN" "$SCRIPT_DIR/../scripts/install-google-drive-oauth-guard.mjs" install

install_plist() (
    local plist="$1" label="${1%.plist}"
    lock_install "$label"

    # Prepare and verify before touching the loaded job or installed definition.
    echo "  Installing $plist..."
    candidate="$LAUNCH_AGENTS/$plist.candidate"
    "$SCRIPT_DIR/render-plist.sh" "$SCRIPT_DIR/$plist" "$candidate"
    # A job-apps.json job owned by this installer gets its signed app; the rest keep the named wrapper.
    "$NODE_BIN" "$SCRIPT_DIR/job-app-program.mjs" "$candidate"
    plutil -lint "$candidate"
    unload_for_install "$label" "$LAUNCH_AGENTS/$plist" "$candidate"
    mv "$candidate" "$LAUNCH_AGENTS/$plist"

    # Bootstrap failures must stop installation before the success message.
    echo "  Loading $label..."
    if ! launchctl bootstrap "$domain" "$LAUNCH_AGENTS/$plist"; then
        echo "ERROR: Failed to bootstrap $label in $domain" >&2
        exit 1
    fi
)

for plist in "${PLISTS[@]}"; do
    install_plist "$plist"
done

# Keep the previous monitor until its replacement has bootstrapped.
remove_plists "${RETIRED[@]}"

keeper_seconds="$(python3 -B "$SCRIPT_DIR/../scripts/fleet/disk-keeper.py" --interval-seconds 2>/dev/null)"

echo ""
echo "✅ Installed! Schedules:"
echo "  - Worktree prune (scripts/worktree-gc-nightly.sh, under the heavy-suite lock): 6:00 AM daily"
echo "  - Marketplace backup prune: hourly"
echo "  - Disk keeper (~/.golems/current/scripts/fleet/disk-keeper.py): every $((keeper_seconds / 60)) minutes"
echo "  - Google Drive OAuth guard: login + every 5 minutes"
echo ""
echo "📋 Commands:"
echo "  Check: $0 --status"
echo "  View logs: tail -f /tmp/golemszikaron-*.log"
echo "  Uninstall: $0 --uninstall"
