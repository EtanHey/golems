#!/usr/bin/env bash
# `bun run test`: the full package suite. On a Mac it takes a heavy slot first.
#
# Every run queues, also one with arguments: `./packages` is always in the command,
# so a path or name argument never makes this a small run. For one file, call
# `bun test --no-env-file ./packages/<package>/...` directly; that takes no slot.
set -euo pipefail
suite=(bun test --no-env-file ./packages "$@")

# The machine decides, not $CI: agent shells on a shared Mac often export CI=1.
# A hosted macOS runner has no helper and takes the unqueued path below.
# $OSTYPE covers a PATH without uname, which must not make a Mac look like Linux.
os="$(uname -s 2>/dev/null)" || os="$OSTYPE"
case "$os" in
  Darwin | darwin*) ;;
  *) exec "${suite[@]}" ;;
esac

# The same pinned helper and the same fallback line as .githooks/pre-push: one set of slots.
HS="${HOME:-}/Gits/golems/.worktrees/hooks-live/scripts/hooks/heavy-suite.py"
if [[ ! -f "$HS" ]] || ! command -v python3 >/dev/null; then
  echo "heavy-suite: helper missing; running unqueued" >&2
  exec "${suite[@]}"
fi

# GOLEMS_HEAVY_PRE_PUSH belongs to the push hook's own call. Inherited here, the helper
# would read our stdin as a ref list and could skip the suite with exit 0.
# Inside a push that holds a slot, the helper verifies that claim and reuses the slot.
unset GOLEMS_HEAVY_PRE_PUSH
exec python3 "$HS" -- "${suite[@]}"
