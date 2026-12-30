#!/usr/bin/env bash
# Return only finished review output to the caller's filters.
finished_review() (
    local output rc=0
    output=$(cr review "$@") || rc=$?
    # Older clients can exit successfully even when the review stopped early.
    # A findings count may end the output or follow "Review complete" before the file list.
    if (( rc != 0 )) || ! awk '
        NF {
            countLine = /^[[:space:]]*(No|[0-9]+) (new )?findings? ✔( · [0-9]+ previous.*)?[[:space:]]*$/
            if (header && countLine) summary = 1
            header = /^Review complete$/
            noChanges = /^[[:space:]]*No (committed |uncommitted )?changes detected\.?[[:space:]]*$/
        }
        END { exit !(summary || countLine || noChanges) }
    ' <<< "$output"; then
        printf 'Review incomplete\n%s\n' "$output" >&2
        exit 1
    fi
    printf '%s\n' "$output"
)
