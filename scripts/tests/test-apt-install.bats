#!/usr/bin/env bats

setup() {
  HELPER="$BATS_TEST_DIRNAME/../ci/apt-install.sh"
  export APT_SOURCES_DIR="$BATS_TEST_TMPDIR/apt" CI_APT_COMMAND_TIMEOUT=1
  export APT_TEST_LOG="$BATS_TEST_TMPDIR/calls" APT_TEST_MODE=success
  export APT_TEST_CHILD_PID="$BATS_TEST_TMPDIR/child.pid"
  mkdir -p "$APT_SOURCES_DIR/sources.list.d" "$BATS_TEST_TMPDIR/bin"
  export PATH="$BATS_TEST_TMPDIR/bin:$PATH"
  unset CI_APT_ARCHIVES_DIR
  cat > "$BATS_TEST_TMPDIR/bin/apt-get" <<'STUB'
#!/usr/bin/env bash
echo "$*" >> "$APT_TEST_LOG"
archives="$APT_TEST_LOG.archives"
for arg in "$@"; do
  case "$arg" in Dir::Cache::Archives=*) archives=${arg#*=} ;; esac
done
package="$archives/fixture.deb"
case "$*" in
  *update)
    count=$(grep -c 'update$' "$APT_TEST_LOG")
    if [[ $APT_TEST_MODE == hang && $count == 1 ]]; then
      sleep 300 &
      sleeper=$!
      echo "$sleeper" > "$APT_TEST_CHILD_PID"
      trap 'wait "$sleeper" || true; echo terminated >> "$APT_TEST_LOG"; exit 143' TERM
      while :; do sleep 0.1; done
    fi
    if [[ $APT_TEST_MODE == hang && $count == 2 ]]; then
      grep -q 'URIs: http://archive.ubuntu.com/ubuntu' "$APT_SOURCES_DIR/sources.list.d/ubuntu.sources" || exit 44
    fi
    if [[ $APT_TEST_MODE == third-party ]]; then
      for source in "$APT_SOURCES_DIR"/sources.list.d/microsoft*; do
        [[ ! -f $source ]] || exit 100
      done
    fi
    [[ $APT_TEST_MODE != fail ]] || exit 42
    ;;
  *--download-only*)
    if [[ ! -s $package ]]; then
      echo fetch >> "$APT_TEST_LOG.downloads"
      if [[ $APT_TEST_MODE == slow && $(grep -cx fetch "$APT_TEST_LOG.downloads") == 1 ]]; then
        exec sleep 300
      fi
      mkdir -p "$archives" || exit 45
      echo synthetic > "$package" || exit 45
      echo complete >> "$APT_TEST_LOG.downloads"
    fi
    ;;
  *install*)
    [[ -s $package ]] || exit 46
    [[ $APT_TEST_MODE != install-fail ]] || exit 43
    if [[ $APT_TEST_MODE == retry && ! -e $APT_TEST_LOG.failed ]]; then
      touch "$APT_TEST_LOG.failed"
      exit 43
    fi
    args="$*"
    echo "${args##*--no-install-recommends }" >> "$APT_TEST_LOG.installed"
    ;;
esac
STUB
  chmod +x "$BATS_TEST_TMPDIR/bin/apt-get"
  cat > "$BATS_TEST_TMPDIR/bin/dpkg" <<'STUB'
#!/usr/bin/env bash
echo "$*" >> "$APT_TEST_LOG.dpkg"
exit 17
STUB
  chmod +x "$BATS_TEST_TMPDIR/bin/dpkg"
}

deb822_sources() {
  cat > "$APT_SOURCES_DIR/sources.list.d/ubuntu.sources" <<'SOURCES'
Types: deb
URIs: mirror+file:/etc/apt/mirrors/ubuntu.list
Suites: noble noble-updates noble-backports
Components: main universe
Signed-By: /usr/share/keyrings/ubuntu-archive-keyring.gpg

Types: deb
URIs: mirror+file:/etc/apt/mirrors/ubuntu-security.list
Suites: noble-security
Components: main universe
SOURCES
}

@test "hung apt is terminated, then deb822 switches and succeeds on attempt two" {
  deb822_sources
  export APT_TEST_MODE=hang
  run bash "$HELPER" bats zsh ripgrep ffmpeg
  [ "$status" -eq 0 ]
  grep -qx terminated "$APT_TEST_LOG"
  [ -s "$APT_TEST_CHILD_PID" ]
  ! kill -0 "$(cat "$APT_TEST_CHILD_PID")" 2>/dev/null || false
  [ "$(grep -c 'update$' "$APT_TEST_LOG")" -eq 2 ]
  grep -q 'URIs: http://archive.ubuntu.com/ubuntu' "$APT_SOURCES_DIR/sources.list.d/ubuntu.sources"
  grep -q 'URIs: http://security.ubuntu.com/ubuntu' "$APT_SOURCES_DIR/sources.list.d/ubuntu.sources"
  grep -q 'Signed-By:' "$APT_SOURCES_DIR/sources.list.d/ubuntu.sources"
  [[ $output == *'attempt 1 failed (124)'* ]] || false
  [[ $output == *'source=direct-archive'* ]] || false
  grep -q 'Acquire::http::Timeout=20.*Acquire::https::Timeout=20.*install -y --no-install-recommends bats zsh ripgrep ffmpeg' "$APT_TEST_LOG"
}

@test "three failures switch legacy sources and return nonzero without a fourth attempt" {
  printf '%s\n' 'deb http://azure.archive.ubuntu.com/ubuntu noble main' \
    'deb-src mirror+file:/etc/apt/mirrors/ubuntu-security.list noble-security main' \
    '# preserve comment' > "$APT_SOURCES_DIR/sources.list"
  export APT_TEST_MODE=fail
  run bash "$HELPER" bats
  [ "$status" -eq 42 ]
  [ "$(grep -c 'update$' "$APT_TEST_LOG")" -eq 3 ]
  [ "$(grep -cx -- '--configure -a' "$APT_TEST_LOG.dpkg")" -eq 2 ]
  grep -qx 'deb http://archive.ubuntu.com/ubuntu noble main' "$APT_SOURCES_DIR/sources.list"
  grep -qx 'deb-src http://security.ubuntu.com/ubuntu noble-security main' "$APT_SOURCES_DIR/sources.list"
  grep -qx '# preserve comment' "$APT_SOURCES_DIR/sources.list"
}

@test "slow first fetch switches to direct and installs all packages offline" {
  deb822_sources
  unset CI_APT_ARCHIVES_DIR
  export APT_TEST_MODE=slow
  start=$SECONDS
  unset CI_APT_COMMAND_TIMEOUT
  export REAL_TIMEOUT
  REAL_TIMEOUT=$(command -v timeout)
  cat > "$BATS_TEST_TMPDIR/bin/timeout" <<'STUB'
#!/usr/bin/env bash
echo "$2" >> "$APT_TEST_LOG.limits"
exec "$REAL_TIMEOUT" "$1" 1 "${@:3}"
STUB
  chmod +x "$BATS_TEST_TMPDIR/bin/timeout"
  run bash "$HELPER" ffmpeg bats sqlite3
  [ "$status" -eq 0 ]
  [ "$((SECONDS - start))" -lt 15 ]
  [ "$(cat "$APT_TEST_LOG.limits")" = "$(printf '%s\n' 25 60 150 150)" ]
  [[ $output == *'attempt 1 failed (124)'* ]] || false
  [[ $output == *'attempt=2/3 source=direct-archive'* ]] || false
  grep -q 'URIs: http://archive.ubuntu.com/ubuntu' "$APT_SOURCES_DIR/sources.list.d/ubuntu.sources"
  [ "$(grep -c 'Keep-Downloaded-Packages=true.*--download-only install -y --no-install-recommends ffmpeg bats sqlite3$' "$APT_TEST_LOG")" -eq 2 ]
  [ "$(grep -c -- '--no-download install' "$APT_TEST_LOG")" -eq 1 ]
  [ "$(grep -cx fetch "$APT_TEST_LOG.downloads")" -eq 2 ]
  [ "$(grep -cx complete "$APT_TEST_LOG.downloads")" -eq 1 ]
  [ "$(cat "$APT_TEST_LOG.installed")" = 'ffmpeg bats sqlite3' ]
}

@test "completed fetch survives a failed offline install and retry" {
  deb822_sources
  export APT_TEST_MODE=retry CI_APT_ARCHIVES_DIR="$BATS_TEST_TMPDIR/cache"
  run bash "$HELPER" bats ffmpeg
  [ "$status" -eq 0 ]
  [[ $output == *'attempt 1 failed (43)'* ]] || false
  [ "$(grep -cF "Dir::Cache::Archives=$CI_APT_ARCHIVES_DIR" "$APT_TEST_LOG")" -eq 6 ]
  [ "$(grep -c -- '--download-only install' "$APT_TEST_LOG")" -eq 2 ]
  [ "$(grep -c -- '--no-download install' "$APT_TEST_LOG")" -eq 2 ]
  [ "$(grep -cx fetch "$APT_TEST_LOG.downloads")" -eq 1 ]
  [ "$(grep -cx complete "$APT_TEST_LOG.downloads")" -eq 1 ]
  [ -s "$CI_APT_ARCHIVES_DIR/fixture.deb" ]
  [ "$(cat "$APT_TEST_LOG.installed")" = 'bats ffmpeg' ]
}

@test "install failures are bounded too, and first-attempt success keeps original sources" {
  deb822_sources
  run bash "$HELPER" bats
  [ "$status" -eq 0 ]
  [ "$(wc -l < "$APT_TEST_LOG" | tr -d ' ')" -eq 3 ]
  grep -q 'mirror+file:' "$APT_SOURCES_DIR/sources.list.d/ubuntu.sources"
  rm "$APT_TEST_LOG"
  export APT_TEST_MODE=install-fail
  run bash "$HELPER" bats
  [ "$status" -eq 43 ]
  [ "$(grep -c -- '--no-download install ' "$APT_TEST_LOG")" -eq 3 ]
}

@test "missing sources files fail clearly before a second apt attempt" {
  export APT_TEST_MODE=fail
  run bash "$HELPER" bats
  [ "$status" -ne 0 ]
  [[ $output == *'apt: source switch failed: no sources file found'* ]] || false
  [ "$(grep -c 'update$' "$APT_TEST_LOG")" -eq 1 ]
}

@test "optional archives directory is created and passed to all apt commands with retention" {
  deb822_sources
  export CI_APT_ARCHIVES_DIR="$BATS_TEST_TMPDIR/downloaded debs"
  run bash "$HELPER" zsh jq
  [ "$status" -eq 0 ]
  [ -d "$CI_APT_ARCHIVES_DIR/partial" ]
  [ "$(grep -cF "Dir::Cache::Archives=$CI_APT_ARCHIVES_DIR" "$APT_TEST_LOG")" -eq 3 ]
  grep -q 'APT::Keep-Downloaded-Packages=true.*install -y --no-install-recommends zsh jq' "$APT_TEST_LOG"
}

@test "default apt cache behavior needs no archives override" {
  deb822_sources
  unset CI_APT_ARCHIVES_DIR
  run bash "$HELPER" bats
  [ "$status" -eq 0 ]
  ! grep -q 'Dir::Cache::Archives' "$APT_TEST_LOG"
}

@test "third-party list and deb822 sources are backed up before the first update" {
  deb822_sources
  cp "$APT_SOURCES_DIR/sources.list.d/ubuntu.sources" "$BATS_TEST_TMPDIR/original"
  for name in microsoft-prod.list microsoft-prod.sources; do
    printf '%s\n' 'broken Microsoft source' > "$APT_SOURCES_DIR/sources.list.d/$name"
  done
  export APT_TEST_MODE=third-party
  run bash "$HELPER" bats
  [ "$status" -eq 0 ]
  [ "$(grep -c 'update$' "$APT_TEST_LOG")" -eq 1 ]
  cmp "$BATS_TEST_TMPDIR/original" "$APT_SOURCES_DIR/sources.list.d/ubuntu.sources"
  for name in microsoft-prod.list microsoft-prod.sources; do
    [ ! -e "$APT_SOURCES_DIR/sources.list.d/$name" ]
    grep -qx 'broken Microsoft source' "$APT_SOURCES_DIR/sources.list.d.disabled-by-ci/$name"
    [[ $output == *"apt: disabled third-party source $name"* ]] || false
  done
}

@test "Ubuntu-only sources are unchanged and need no backup directory" {
  deb822_sources
  printf '%s\n' 'deb http://archive.ubuntu.com/ubuntu noble main' > "$APT_SOURCES_DIR/sources.list"
  cp "$APT_SOURCES_DIR/sources.list.d/ubuntu.sources" "$BATS_TEST_TMPDIR/original"
  run bash "$HELPER" bats
  [ "$status" -eq 0 ]
  [ "$(grep -c 'update$' "$APT_TEST_LOG")" -eq 1 ]
  cmp "$BATS_TEST_TMPDIR/original" "$APT_SOURCES_DIR/sources.list.d/ubuntu.sources"
  grep -qx 'deb http://archive.ubuntu.com/ubuntu noble main' "$APT_SOURCES_DIR/sources.list"
  [ ! -e "$APT_SOURCES_DIR/sources.list.d.disabled-by-ci" ]
  [[ $output != *'disabled third-party source'* ]] || false
}
