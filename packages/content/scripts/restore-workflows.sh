#!/bin/bash
# Restore n8n workflows from the workflows/ directory.
#
# Usage: bash scripts/restore-workflows.sh [n8n-url]
#
# Use the last backup list. Older folders select the newest export per ID.

set -euo pipefail

N8N_URL="${1:-http://localhost:5678}"
WORKFLOWS_DIR="$(dirname "$0")/../workflows"

echo "Restoring workflows to $N8N_URL..."

python3 "$(dirname "$0")/workflow_snapshot.py" restore "$N8N_URL/api/v1/workflows" "$WORKFLOWS_DIR"
