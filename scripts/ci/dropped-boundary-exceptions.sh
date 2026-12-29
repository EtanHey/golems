#!/usr/bin/env bash
# Old commits are scanned with today's list. Only files present at the
# public start can already be covered by the baseline.
set -uo pipefail
export LC_ALL=C
[[ -n ${1-} && $# -le 2 ]] || { echo "usage: $0 <start commit> [list file]" >&2; exit 2; }
list=${2-.publish-boundary-allow}
shallow=$(git rev-parse --is-shallow-repository) || exit 2
[[ $shallow == false ]] || { echo "Full history required" >&2; exit 2; }
base=$(git rev-parse --verify --end-of-options "$1^{commit}") || exit 2
git merge-base --is-ancestor "$base" HEAD || { echo "Start must be an ancestor of HEAD" >&2; exit 2; }

# Follow both sides of merges, including additions made in merge resolutions.
# Mark additions distinctly from patch headers, even for paths starting with +.
missing=$(
  git log --full-history --diff-merges=first-parent --no-renames --no-color \
    --format= -p --output-indicator-new='>' "$base..HEAD" -- .publish-boundary-allow |
    awk '{
      sub(/\r$/, "")
      if (FILENAME != "-") listed[$0] = 1
      else if (/^>[^#]/ && !(substr($0, 2) in listed)) print substr($0, 2)
    }' /dev/fd/3 - 3<"$list" | sort -u
) || exit 2

rc=0
while IFS= read -r path; do
  [[ -n $path ]] || continue
  entry=$(git --literal-pathspecs ls-tree "$base" -- "$path") || exit 2
  [[ -z $entry ]] || continue
  printf '%s\n' "$path"
  rc=1
done <<< "$missing"
exit "$rc"
