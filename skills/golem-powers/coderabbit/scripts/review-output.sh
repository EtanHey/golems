#!/usr/bin/env bash
# Return only finished review output to the caller's filters.
finished_review() (
    local output last rc=0
    output=$(cr review "$@") || rc=$?
    # Older clients can exit successfully even when the review stopped early.
    last=$(awk 'NF { line=$0 } END { print line }' <<< "$output")
    if (( rc != 0 )) || ! grep -Eq '^[[:space:]]*((No|[0-9]+) (new )?findings? ✔( · [0-9]+ previous.*)?|No (committed |uncommitted )?changes detected\.?)[[:space:]]*$' <<< "$last"; then
        printf 'Review incomplete\n%s\n' "$output" >&2
        exit 1
    fi
    printf '%s\n' "$output"
)
