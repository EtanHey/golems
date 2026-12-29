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

files=("$WORKFLOWS_DIR"/*.json)
# Return only array indices so paths never need shell parsing.
selected=$(python3 -c '
import json, os, sys

from datetime import datetime

def updated_at(value):
    if not isinstance(value, str):
        return None
    try:
        stamp = datetime.fromisoformat(value[:-1] + "+00:00" if value.endswith("Z") else value)
        return stamp if stamp.tzinfo else None
    except ValueError:
        return None

manifest = os.path.join(os.path.dirname(sys.argv[1]), ".workflow-list")
selected = None
if os.path.exists(manifest):
    with open(manifest) as source:
        names = json.load(source)
    if not isinstance(names, list) or not all(isinstance(name, str) for name in names):
        sys.exit("Invalid workflow list")
    selected = set(names)
    available = {os.path.basename(path) for path in sys.argv[1:] if os.path.isfile(path)}
    if not selected.issubset(available):
        sys.exit("Missing workflow export from backup list")
else:
    print("Warning: no workflow list found, restoring legacy exports", file=sys.stderr)

groups = {}
for index, path in enumerate(sys.argv[1:]):
    if selected is not None and os.path.basename(path) not in selected:
        continue
    if not os.path.isfile(path):
        continue
    with open(path) as source:
        workflow = json.load(source)
    workflow_id = workflow.get("id")
    key = ("file", index) if workflow_id is None else ("id", str(workflow_id))
    groups.setdefault(key, []).append((updated_at(workflow.get("updatedAt")), os.stat(path).st_mtime_ns, index))

indices = []
for exports in groups.values():
    field = 0 if all(row[0] is not None for row in exports) else 1
    newest = max(row[field] for row in exports)
    winners = [row[2] for row in exports if row[field] == newest]
    if len(winners) != 1:
        sys.exit("Cannot identify the newest export for a duplicate workflow ID")
    indices.extend(winners)
print(*sorted(indices))
' "${files[@]}")

COUNT=0
for index in $selected; do
  file=${files[$index]}

  NAME=$(python3 -c 'import json, sys; print(json.load(open(sys.argv[1])).get("name", "unknown"))' "$file")
  echo "  Importing: $NAME"

  code=$(curl -sS -o /dev/null -w '%{http_code}' -X POST "$N8N_URL/api/v1/workflows" \
    -H "Content-Type: application/json" \
    -d "@$file") || {
    echo "Restore failed (connection error) after $COUNT workflows" >&2
    exit 1
  }
  if [[ "$code" != 2?? ]]; then
    echo "Restore failed (HTTP $code) after $COUNT workflows" >&2
    exit 1
  fi

  COUNT=$((COUNT + 1))
done

echo "Restored $COUNT workflows"
