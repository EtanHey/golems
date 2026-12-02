#!/bin/bash
# Install the golems launchd agents
#
# Usage: ./install.sh [--uninstall]

set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
LAUNCH_AGENTS="$HOME/Library/LaunchAgents"
NODE_BIN="$(command -v node)"

PLISTS=(
    "com.golems.worktree-gc.plist"
    "com.golems.marketplace-gc.plist"
)
RETIRED=("com.golemszikaron.briefing.plist" "com.golems.agent-browser-reap.plist")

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

echo "🚀 Installing golems launchd agents..."

# Ensure LaunchAgents directory exists
mkdir -p "$LAUNCH_AGENTS"

remove_plists "${RETIRED[@]}"

"$NODE_BIN" "$SCRIPT_DIR/../scripts/install-google-drive-oauth-guard.mjs" install

for plist in "${PLISTS[@]}"; do
    label="${plist%.plist}"

    # Prepare and verify before touching the loaded job or installed definition.
    echo "  Installing $plist..."
    candidate="$LAUNCH_AGENTS/$plist.candidate"
    "$SCRIPT_DIR/render-plist.sh" "$SCRIPT_DIR/$plist" "$candidate"
    # A job-apps.json job owned by this installer gets its signed app; the rest keep the named wrapper.
    "$NODE_BIN" "$SCRIPT_DIR/job-app-program.mjs" "$candidate"
    plutil -lint "$candidate"
    unload_label "$label"
    mv "$candidate" "$LAUNCH_AGENTS/$plist"

    # Bootstrap failures must stop installation before the success message.
    echo "  Loading $label..."
    if ! launchctl bootstrap "$domain" "$LAUNCH_AGENTS/$plist"; then
        echo "ERROR: Failed to bootstrap $label in $domain" >&2
        exit 1
    fi
done

echo ""
echo "✅ Installed! Schedules:"
echo "  - Worktree prune (scripts/worktree-gc-nightly.sh, under the heavy-suite lock): 6:00 AM daily"
echo "  - Marketplace backup prune: hourly"
echo "  - Google Drive OAuth guard: login + every 5 minutes"
echo ""
echo "📋 Commands:"
echo "  View logs: tail -f /tmp/golemszikaron-*.log"
echo "  Uninstall: $0 --uninstall"
