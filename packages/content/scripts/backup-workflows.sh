#!/bin/bash
# Backup n8n workflows to the workflows/ directory.
#
# Usage: bash scripts/backup-workflows.sh [n8n-url]
#
# Exports all workflows from n8n via REST API and saves them
# as individual JSON files named by workflow ID + name.

set -euo pipefail

N8N_URL="${1:-http://localhost:5678}"
WORKFLOWS_DIR="$(dirname "$0")/../workflows"
TIMESTAMP=$(date +%Y%m%d_%H%M%S)

mkdir -p "$WORKFLOWS_DIR"

echo "Backing up workflows from $N8N_URL..."

python3 "$(dirname "$0")/workflow_snapshot.py" backup "$N8N_URL/api/v1/workflows" "$WORKFLOWS_DIR"

echo "Backup complete at $TIMESTAMP"
