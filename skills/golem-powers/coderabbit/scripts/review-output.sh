#!/usr/bin/env bash
# Return only finished review output to the caller's filters.
finished_review() (
    local errors output rc=0 diagnostic
    errors=$(mktemp) || exit 1
    trap 'rm -f "$errors"' EXIT
    output=$(cr review "$@" 2>"$errors") || rc=$?
    cat "$errors" >&2
    diagnostic='rate[ _-]?limit(ed|[ _-](exceeded|reached|hit)|:|$)|too many requests|not (authenticated|logged in|signed in)|authentication (failed|required)|please (sign|log)[ -]?in|cr auth login|(sign|log)[ -]?in (required|to continue)'
    if (( rc != 0 )) || grep -qiE "$diagnostic" "$errors" ||
        { [[ $(grep -c '[^[:space:]]' <<< "$output" || true) -le 5 ]] &&
          grep -qiE "^[^[:alnum:]]*((error|warning|fatal|cli|you are|http 429)[^[:alnum:]]+)*($diagnostic)" <<< "$output"; }; then
        printf 'Review incomplete\n%s\n' "$output" >&2
        exit 1
    fi
    printf '%s\n' "$output"
)
