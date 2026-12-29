#!/usr/bin/env bats

load 'lib/node-home.bash'

setup() {
    cd "$BATS_TEST_TMPDIR"
    installer="$BATS_TEST_DIRNAME/../../launchd/install-stalker-morning-digest.sh"
    plist="$PWD/Library/LaunchAgents/com.golems.stalker-morning-digest.plist"
    mkdir -p Library/LaunchAgents
    echo previous > "$plist"
    printf '%s\n' '#!/bin/bash' 'echo "$1" >> calls' \
        'case "$1" in' \
        '  bootout) touch pending; exit 1 ;;' \
        '  print) test ! -f gone ;;' \
        '  bootstrap) test -f gone || exit 5' \
        '    if [[ -f fail-new ]]; then' \
        '      grep -qx previous "$3" || exit 5' \
        '      cp "$3" reloaded' \
        '    fi ;;' \
        'esac' > launchctl
    printf '%s\n' '#!/bin/bash' 'if [[ -f pending && -f delayed ]]; then touch gone; fi' > sleep
    printf '%s\n' '#!/bin/bash' 'exit 0' > plutil
    chmod +x launchctl sleep plutil
}

digest_job() {
    env -i HOME="$PWD" GOLEMS_ROOT="$PWD" NODE_BIN="$(fixture_node)" \
        PATH="$PWD:/usr/bin:/bin" bash "$installer" "$@"
}

@test "uninstall keeps the plist while the digest job remains loaded" {
    run digest_job --uninstall
    [ "$status" -ne 0 ]
    [[ "$output" == *"still loaded"* ]] || false
    [ "$(cat "$plist")" = previous ]
    grep -qx bootout calls
}

@test "digest uninstall refuses an install lock even when skipping launchctl" {
    mkdir -p "$plist.install-lock/owner-$$-1-aaaaaaaa"
    touch delayed
    for option in '' --skip-launchctl; do
        run digest_job --uninstall ${option:+"$option"}
        [ -f "$plist" ]
        [ "$status" -eq 1 ]
        [[ "$output" == *"another install holds com.golems.stalker-morning-digest (PID $$ "* ]] || false
        [ ! -f calls ]
    done
}

@test "install waits for the previous digest job to depart before bootstrap" {
    touch delayed
    run digest_job
    [ "$status" -eq 0 ]
    [ "$(tail -1 calls)" = bootstrap ]
    [ -f gone ]
}

@test "install leaves the original plist when the digest job cannot depart" {
    run digest_job
    [ "$status" -ne 0 ]
    [[ "$output" == *"still loaded"* ]] || false
    [ "$(cat "$plist")" = previous ]
    ! grep -qx bootstrap calls
}

@test "digest reinstall restores its previous job after a failed bootstrap" {
    touch delayed fail-new
    run digest_job
    [ "$status" -ne 0 ]
    [ -f gone ]
    [ "$(grep -cx bootstrap calls)" -eq 2 ]
    [ "$(cat "$plist")" = previous ]
    cmp "$plist" reloaded
}
