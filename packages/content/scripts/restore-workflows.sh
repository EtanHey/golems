#!/bin/bash
# Restore n8n workflows from the workflows/ directory.
#
# Usage: bash scripts/restore-workflows.sh [n8n-url]
#
# Import the newest export per workflow ID and each standalone template.

set -euo pipefail

N8N_URL="${1:-http://localhost:5678}"
WORKFLOWS_DIR="$(dirname "$0")/../workflows"

echo "Restoring workflows to $N8N_URL..."

files=("$WORKFLOWS_DIR"/*.json)
# Return only array indices so paths never need shell parsing.
selected=$(python3 -c '
import json, os, sys

latest = {}
for index, path in enumerate(sys.argv[1:]):
    if not os.path.isfile(path):
        continue
    with open(path) as source:
        workflow_id = json.load(source).get("id")
    key = ("file", index) if workflow_id is None else ("id", str(workflow_id))
    stamp = os.stat(path).st_mtime_ns
    if key not in latest or stamp > latest[key][0]:
        latest[key] = (stamp, index)
    elif stamp == latest[key][0]:
        latest[key] = (stamp, None)

indices = [index for _, index in latest.values()]
if None in indices:
    sys.exit("Cannot identify the newest export for a duplicate workflow ID")
print(*sorted(indices))
' "${files[@]}")

COUNT=0
for index in $selected; do
  file=${files[$index]}

  NAME=$(python3 -c 'import json, sys; print(json.load(open(sys.argv[1])).get("name", "unknown"))' "$file")
  echo "  Importing: $NAME"

  code=$(curl -sS -o /dev/null -w '%{http_code}' -X POST "$N8N_URL/api/v1/workflows" \
    -H "Content-Type: application/json" \
    -d "@$file")
  if [[ "$code" != 2?? ]]; then
    echo "Restore failed (HTTP $code) after $COUNT workflows" >&2
    exit 1
  fi

  COUNT=$((COUNT + 1))
done

echo "Restored $COUNT workflows"
