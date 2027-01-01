#!/usr/bin/env bats
load lib/worktree-gc-notice.bash

@test "malformed notice state blocks deletion" { bad_state malformed; }
@test "unreadable notice state blocks deletion" { bad_state unreadable; }
@test "symlink notice state blocks deletion" { bad_state link; }
@test "interrupted notice state blocks deletion" { bad_state interrupted; }

@test "missing notice config blocks deletion" { bad_delivery config; }
@test "missing inbox blocks deletion" { bad_delivery missing; }
@test "read-only inbox blocks deletion" { bad_delivery readonly; }

@test "an outbox that was carried away is made again and still permits removal" {
  candidate
  printf '{"inbox":"%s","leads":{},"default":"@sample","create":true}' "$NOTICE_INBOX" > "$config"
  mv "$NOTICE_INBOX" "$NOTICE_INBOX.carried"
  night 0
  grep -F '1 worktrees go tomorrow' "$NOTICE_INBOX"
  mv "$NOTICE_INBOX" "$NOTICE_INBOX.carried"
  night 24
  [ ! -e "$tree" ]
  grep -F '1 removed today' "$NOTICE_INBOX"
}

@test "a carried outbox in a folder that is not there still blocks deletion" {
  candidate
  night 0
  printf '{"inbox":"%s","leads":{},"default":"@sample","create":true}' "$HOME/no-such-folder/inbox" > "$config"
  night 24 2
  [ -d "$tree" ]
}

@test "a Mac without notice settings keeps every checkout and ends well" {
  candidate
  rm "$config"
  night 0
  [[ -d "$tree" && "$output" == *"NOTICE-SKIPPED $repo: no $config, so 1 worktrees stay"* ]] || false
}

@test "notice settings that cannot be read still fail the night" {
  candidate
  echo '{' > "$config"
  night 0 2
}
