#!/bin/bash
# A separate entry point keeps an older pin from running a full worktree pass.
set -eu
here="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd -P)"
exec /bin/bash "$here/worktree-gc-nightly.sh" --marketplace-only
