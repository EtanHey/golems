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

# Fetch all pages before replacing any saved export.
python3 -c "
import json, os, re, subprocess, sys, tempfile
from urllib.parse import urlencode

endpoint, directory = sys.argv[1:]
url = endpoint
seen = set()
workflows = []
while True:
    page = subprocess.run(['curl', '-fsS', url, '-H', 'Content-Type: application/json'],
                          stdout=subprocess.PIPE)
    if page.returncode:
        sys.exit('Could not fetch workflow page')
    data = json.loads(page.stdout)
    items = data.get('data')
    if not isinstance(items, list):
        sys.exit('Expected a workflow list')
    workflows.extend(items)
    cursor = data.get('nextCursor')
    if cursor is None or cursor == '':
        break
    if not isinstance(cursor, str) or cursor in seen:
        sys.exit('Invalid or repeated workflow cursor')
    seen.add(cursor)
    url = endpoint + '?' + urlencode({'cursor': cursor})

exports = []
for wf in workflows:
    wf_id = wf.get('id', 'unknown')
    name = wf.get('name', 'untitled')
    # Sanitize name for filename
    safe_name = re.sub(r'[^a-zA-Z0-9_-]', '_', name.lower())
    filename = f'{wf_id}_{safe_name}.json'

    with open(os.path.join(directory, filename), 'w') as f:
        json.dump(wf, f, indent=2)

    exports.append(filename)
    print(f'  Saved: {filename}')

# Publish the complete selection together, including an empty snapshot.
manifest = tempfile.NamedTemporaryFile(mode='w', dir=directory, delete=False)
try:
    with manifest:
        json.dump(exports, manifest)
    os.replace(manifest.name, os.path.join(directory, '.workflow-list'))
except BaseException:
    os.unlink(manifest.name)
    raise

print(f'\nBacked up {len(workflows)} workflows to {directory}/')
" "$N8N_URL/api/v1/workflows" "$WORKFLOWS_DIR"

echo "Backup complete at $TIMESTAMP"
