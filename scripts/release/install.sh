#!/bin/sh
# Bootstrap needs only standard macOS/Linux utilities, curl, tar and shasum.
# GNU -T and BSD -h both replace the symlink itself, including directory targets.
select_atomic_move() {
  if mv --version >/dev/null 2>&1; then mv_noderef=-fT; else mv_noderef=-fh; fi
}
atomic_move() { mv "$mv_noderef" "$1" "$2"; }
fail() { printf 'golems install: %s\n' "$*" >&2; exit 1; }
# Parse JSON without a runtime dependency. Only selected scalar fields are
# emitted; scan a character array so macOS awk does not repeatedly copy the
# full document. Unselected strings are validated without building their value.
json_fields() {
  awk -v catalog="${3-false}" '
  function bad() { exit 1 }
  function ws() { while (pos <= size && ch[pos] ~ /[ \t\r\n]/) pos++ }
  function selected(p) { return catalog=="true" || p ~ /^(version|commit|tarball_sha256|manifest_sha256|source|private_gate|files\.[0-9]+\.(path|sha256|mode)|([0-9]+\.)?(tag_name|draft|prerelease|created_at))$/ }
  function str(capture, out,c,e,h,i) {
    if (ch[pos++] != "\"") bad()
    while (pos <= size) {
      c=ch[pos++]; if (c=="\"") return out
      if (c ~ /[[:cntrl:]]/) bad()
      if (c=="\\") {
        e=ch[pos++]
        if (e=="u") { h=""; for(i=0;i<4;i++) h=h ch[pos+i]; if (length(h)!=4 || h ~ /[^0-9a-fA-F]/) bad(); pos+=4; c="\\u" h }
        else if (e ~ /^["\\\/]$/) c=e
        else if (e ~ /^[bfnrt]$/) c="\\" e
        else bad()
      }
      if (capture) out=out c
    }
    bad()
  }
  function value(p, c,k,n,v,q) {
    ws(); c=ch[pos]
    if (c=="{" || c=="[") {
      if(catalog=="true") print p "\t" (c=="{" ? "object" : "array")
      pos++; ws(); q=(c=="{" ? "}" : "]")
      if (ch[pos]==q) {pos++; if(p=="" && q=="]") print "length\t0"; return}
      n=0
      while (1) {
        ws(); if (c=="{") {k=str(1); ws(); if(ch[pos++]!=":") bad()} else k=n++
        v=(p=="" ? k : p "." k); if (seen[v]++) bad(); value(v); ws()
        k=ch[pos++]; if(k==q) {if(p=="" && q=="]") print "length\t" n; return}; if(k!=",") bad()
      }
    }
    if (c=="\"") v=str(selected(p))
    else { v=""; while (pos<=size && ch[pos] !~ /[ \t\r\n,}\]]/) v=v ch[pos++]
      if(v !~ /^(true|false|null|-?(0|[1-9][0-9]*)(\.[0-9]+)?([eE][+-]?[0-9]+)?)$/) bad()
    }
    if (selected(p)) print p "\t" v (catalog=="true" ? "\t" (c=="\"" ? "string" : "scalar") : "")
  }
  {nchars=split($0,line,""); for(j=1;j<=nchars;j++) ch[++size]=line[j]; ch[++size]="\n"} END {pos=1; value(""); ws(); if(pos<=size) bad()}
  ' "$1" > "$2" || fail "invalid JSON: $1"
}
# Skill names of retired layers, all or none. A release from before the list retires nothing.
# Fields added later are ignored, so an older installer can still install a newer release.
read_retired_skills() {
  : > "$work/retired-skills"
  [ -e "$1" ] || return 0
  json_fields "$1" "$work/retired.tsv" true
  awk -F '\t' '
    # Containers have two fields; a third says the value is a string or a scalar.
    $1=="layers" {if($2!="array" || NF!=2) exit 1; list=1; next}
    $1 ~ /^layers\.[0-9]+$/ {if($2!="object" || NF!=2) exit 1; layers++; next}
    $1 ~ /^layers\.[0-9]+\.skills$/ {if($2!="array" || NF!=2) exit 1; skills++; next}
    $1 ~ /^layers\.[0-9]+\.skills\.[0-9]+$/ {
      if($3!="string" || $2 !~ /^[A-Za-z0-9][A-Za-z0-9_-]*$/) exit 1
      print $2
    }
    END {if(!list || layers!=skills) exit 1}
  ' "$work/retired.tsv" > "$work/retired-skills" || fail "invalid list of retired layers: $1"
}
main() {
set -eu
umask 077
select_atomic_move
channel=nightly prefix=${HOME:?HOME is required}/.golems from='' sums='' replace=false preserve_releases=false
while [ "$#" -gt 0 ]; do
  case "$1" in
    --replace-checkout-links) replace=true; shift; continue ;;
    --preserve-releases) preserve_releases=true; shift; continue ;;
    --channel|--prefix|--from-file|--sums)
      [ "$#" -ge 2 ] && [ -n "$2" ] || fail "missing value for $1"
      case "$1" in --channel) channel=$2 ;; --prefix) prefix=$2 ;; --from-file) from=$2 ;; --sums) sums=$2 ;; esac
      shift 2 ;;
    --help) printf '%s\n' 'install.sh [--channel nightly|<tag>] [--prefix PATH] [--from-file TARBALL --sums SHA256SUMS] [--replace-checkout-links] [--preserve-releases]'; exit 0 ;;
    *) fail "unknown option: $1" ;;
  esac
done
case "$channel" in ''|*[!A-Za-z0-9._-]*) fail 'invalid channel/tag' ;; esac
[ -z "$from$sums" ] || { [ -n "$from" ] && [ -n "$sums" ]; } || fail '--from-file and --sums must be used together'
# shellcheck disable=SC2088 # Accept a literal tilde supplied as an argument.
case "$prefix" in '~') prefix=$HOME ;; '~/'*) prefix=$HOME/${prefix#\~/} ;; esac
case "$prefix" in -*) fail 'prefix must not start with a dash' ;; esac
for client in .claude .agents .codex; do
  [ ! -L "$HOME/$client" ] || fail "$HOME/$client must not be a symlink"
  [ "$client" = .codex ] || [ ! -L "$HOME/$client/skills" ] || fail "$HOME/$client/skills must not be a symlink"
done
mkdir -p "$prefix"
prefix=$(CDPATH='' cd -P "$prefix" && pwd)
for name in releases bin; do
  [ ! -L "$prefix/$name" ] || fail "$prefix/$name must not be a symlink"
  mkdir -p "$prefix/$name"
done
for name in current release.json release-history release-prune-plan; do
  [ ! -e "$prefix/$name" ] || [ -L "$prefix/$name" ] || [ "$name" != current ] || fail 'current exists and is not a symlink'
  [ "$name" = current ] || [ ! -L "$prefix/$name" ] || fail "$name must not be a symlink"
  [ "$name" = current ] || [ ! -e "$prefix/$name" ] || [ -f "$prefix/$name" ] || fail "$name must be a regular file"
done
mkdir "$prefix/.install-lock" 2>/dev/null || fail "another install is active (or stale lock needs inspection): $prefix/.install-lock"
work='' hooks_pending=false previous_current=''
rollback_activation() {
  if [ -n "$previous_current" ]; then
    ln -s "$previous_current" "$work/restore-current"
    atomic_move "$work/restore-current" "$prefix/current"
  else rm -f "$prefix/current"; fi
  if [ -f "$work/previous-release.json" ]; then
    atomic_move "$work/previous-release.json" "$prefix/release.json"
  else rm -f "$prefix/release.json"; fi
}
cleanup() {
  if [ "$hooks_pending" = true ]; then rollback_activation; fi
  [ -z "$work" ] || rm -rf "$work"; rmdir "$prefix/.install-lock"
}
trap cleanup 0
trap 'exit 1' 1 2 3 15
work=$(mktemp -d "$prefix/.install-XXXXXXXX")
read_current() {
  previous_current=''
  if [ -L "$prefix/current" ]; then
    previous_current=$(readlink "$prefix/current") || fail 'cannot read current release link'
  fi
}
installed_release=$(CDPATH='' cd -P "$prefix/current" 2>/dev/null && pwd) || installed_release=''
running_release=$(CDPATH='' cd -P "$(dirname "$0")/../.." 2>/dev/null && pwd) || running_release=''

hash() { shasum -a 256 "$1" | awk '{print $1}'; }
check_sum() {
  expected=$(awk -v name="$2" '$2==name {h=$1; n++} END {if(n!=1 || length(h)!=64 || h ~ /[^0-9a-f]/) exit 1; print h}' "$work/SHA256SUMS") || fail "missing/ambiguous checksum: $2"
  [ "$(hash "$1")" = "$expected" ] || fail "checksum mismatch: $2"
}
# Follow redirects ourselves: curl can restrict protocols but not redirect hosts.
download() {
  download_url=$1 download_path=$2 redirects=0
  while :; do
    case "$download_url" in
      https://api.github.com/*|https://github.com/*|https://objects.githubusercontent.com/*|https://release-assets.githubusercontent.com/*) ;;
      *) fail "refusing download host: $download_url" ;;
    esac
    set -- -sS --retry 2 --connect-timeout 20 --max-time 120 --proto '=https' --proto-redir '=https'
    case "$download_url" in https://api.github.com/*)
      [ -z "${GITHUB_TOKEN-}" ] || set -- "$@" -H "Authorization: Bearer $GITHUB_TOKEN" ;;
    esac
    response=$(curl "$@" "$download_url" -o "$download_path" -w '%{http_code}\n%{redirect_url}') || fail 'download transport failed'
    status=$(printf '%s\n' "$response" | sed -n '1p')
    case "$status" in
      200) return ;;
      301|302|303|307|308)
        [ "$redirects" -lt 5 ] || fail 'too many download redirects'
        download_url=$(printf '%s\n' "$response" | sed -n '2p'); redirects=$((redirects + 1)) ;;
      403|429)
        download_host=${download_url#https://}; download_host=${download_host%%/*}
        case "$download_host" in api.github.com) download_source='GitHub API' ;; *) download_source='GitHub asset download' ;; esac
        fail "$download_source access denied by $download_host (HTTP $status; possible rate limit). Wait before retrying or set GITHUB_TOKEN for authenticated API requests." ;;
      *) fail "download failed (HTTP $status)" ;;
    esac
  done
}
# Reconcile a verified installed generation without fetching or unpacking it again.
reuse_current=false
use_current() {
  printf '%s\n' "$1" | awk '!/^([0-9][0-9][0-9][0-9]\.[0-9][0-9]\.[0-9][0-9]-[0-9a-f]+)$/ || length!=18 {exit 1}' || return 0
  read_current
  [ "$previous_current" = "releases/$1" ] || return 0
  [ -f "$prefix/release.json" ] || return 0
  json_fields "$prefix/release.json" "$work/installed.tsv"
  [ "$(awk -F '\t' '$1=="version" {print $2}' "$work/installed.tsv")" = "$1" ] || return 0
  installed_tarball_sha=$(awk -F '\t' '$1=="tarball_sha256" {print $2}' "$work/installed.tsv")
  installed_manifest_sha=$(awk -F '\t' '$1=="manifest_sha256" {print $2}' "$work/installed.tsv")
  printf '%s\n%s\n' "$installed_tarball_sha" "$installed_manifest_sha" | awk 'length!=64 || /[^0-9a-f]/ {exit 1}' || return 0
  [ -d "$prefix/releases/$1" ] && [ ! -L "$prefix/releases/$1" ] || fail 'existing release is not a directory'
  cp "$prefix/releases/$1/MANIFEST.json" "$work/MANIFEST.json"
  [ "$(hash "$work/MANIFEST.json")" = "$installed_manifest_sha" ] || fail 'existing release manifest mismatch'
  reuse_current=true
}
if [ -n "$from" ]; then
  filename=$(basename "$from"); cp "$from" "$work/$filename"; cp "$sums" "$work/SHA256SUMS"
  case "$filename" in golems-*.tar.gz) offline_version=${filename#golems-}; use_current "${offline_version%.tar.gz}" ;; esac
else
  api=https://api.github.com/repos/EtanHey/golems/releases
  tag=$channel
  if [ "$channel" = nightly ]; then
    page=1
    : > "$work/candidates"
    while :; do
      download "$api?per_page=100&page=$page" "$work/api.json"
      json_fields "$work/api.json" "$work/api.tsv"
      count=$(awk -F '\t' '$1=="length" {print $2}' "$work/api.tsv")
      case "$count" in ''|*[!0-9]*) fail 'invalid nightly release page' ;; esac
      [ "$count" -le 100 ] || fail 'invalid nightly release page size'
      awk -F '\t' '{split($1,k,"."); a[k[1],k[2]]=$2; ids[k[1]]=1} END {for(i in ids) if(a[i,"draft"]=="false") print a[i,"created_at"] "\t" a[i,"tag_name"]}' "$work/api.tsv" >> "$work/candidates"
      [ "$count" -eq 100 ] || break
      [ "$page" -lt 10 ] || fail 'nightly release page cap (10) exceeded; pin --channel <tag> instead'
      page=$((page + 1))
    done
    tag=$(sort -r "$work/candidates" | awk -F '\t' 'NR==1 {print $2}')
    [ -n "$tag" ] || fail 'no published nightly release found'
  fi
  printf '%s\n' "$tag" | awk '!/^v[0-9][0-9][0-9][0-9]\.[0-9][0-9]\.[0-9][0-9]-[0-9a-f]+$/ {exit 1}' || fail 'unsupported release tag'
  use_current "${tag#v}"
  filename=golems-${tag#v}.tar.gz
  if [ "$reuse_current" = true ]; then
    printf '%s  %s\n%s  MANIFEST.json\n' "$installed_tarball_sha" "$filename" "$installed_manifest_sha" > "$work/SHA256SUMS"
  else
    download "$api/tags/$tag" "$work/release.json"
    json_fields "$work/release.json" "$work/api.tsv"
    [ "$(awk -F '\t' '$1=="draft" {print $2}' "$work/api.tsv")" = false ] || fail 'release is a draft'
    [ "$(awk -F '\t' '$1=="tag_name" {print $2}' "$work/api.tsv")" = "$tag" ] || fail 'release tag mismatch'
    filename=golems-${tag#v}.tar.gz
    url=https://github.com/EtanHey/golems/releases/download/$tag
    download "$url/$filename" "$work/$filename"
    download "$url/SHA256SUMS" "$work/SHA256SUMS"
    download "$url/MANIFEST.json" "$work/MANIFEST.json"
  fi
fi
printf '%s\n' "$filename" | awk '!/^golems-[0-9][0-9][0-9][0-9]\.[0-9][0-9]\.[0-9][0-9]-[0-9a-f]+\.tar\.gz$/ {exit 1}' || fail 'unsupported tarball filename'
if [ -n "$from" ] || [ "$reuse_current" = false ]; then
  check_sum "$work/$filename" "$filename"
  tarball_sha256=$(hash "$work/$filename")
  [ "$reuse_current" = false ] || [ "$tarball_sha256" = "$installed_tarball_sha" ] || fail 'checksum mismatch: existing release tarball'
else
  tarball_sha256=$installed_tarball_sha
fi
if [ "$reuse_current" = false ]; then
# Reject traversal, duplicate files, links and special entries before extraction.
tar -tzf "$work/$filename" > "$work/members"
awk '{sub(/^\.\//,""); if($0=="" || $0 ~ /[^A-Za-z0-9_.\/+@-]/ || $0 ~ /^\// || $0 ~ /(^|\/)\.\.?($|\/)/ || ($0 !~ /\/$/ && seen[$0]++)) exit 1}' "$work/members" || fail 'unsafe archive path'
awk '{sub(/^\.\//,""); if($0 !~ /\/$/) print}' "$work/members" | sort > "$work/archive-files"
tar -tvzf "$work/$filename" > "$work/types"
awk 'substr($0,1,1)!="-" && substr($0,1,1)!="d" {exit 1}' "$work/types" || fail 'unsafe archive entry type'
if [ -n "$from" ]; then tar -xOzf "$work/$filename" MANIFEST.json > "$work/MANIFEST.json"; fi
fi
check_sum "$work/MANIFEST.json" MANIFEST.json
manifest_sha256=$(hash "$work/MANIFEST.json")
json_fields "$work/MANIFEST.json" "$work/manifest.tsv"
version=$(awk -F '\t' '$1=="version" {print $2}' "$work/manifest.tsv")
commit=$(awk -F '\t' '$1=="commit" {print $2}' "$work/manifest.tsv")
[ "$filename" = "golems-$version.tar.gz" ] && [ "${#version}" -eq 18 ] || fail 'manifest version mismatch'
[ "${#commit}" -eq 40 ] && [ "$version" = "${version%-*}-$(printf '%.7s' "$commit")" ] || fail 'manifest commit mismatch'
case "$commit" in *[!0-9a-f]*) fail 'invalid commit' ;; esac
awk -F '\t' '$1 ~ /^files\./ {split($1,k,"."); a[k[2],k[3]]=$2; ids[k[2]]=1} END {for(i in ids) {p=a[i,"path"]; h=a[i,"sha256"]; m=a[i,"mode"]; if(p=="" || p ~ /[^A-Za-z0-9_.\/+@-]/ || p ~ /^\// || p ~ /(^|\/)\.\.?($|\/)/ || p=="MANIFEST.json" || seen[p]++ || length(h)!=64 || h ~ /[^0-9a-f]/ || (m!="0644" && m!="0755")) exit 1; print p "\t" h "\t" m; n++} if(!n) exit 1}' "$work/manifest.tsv" > "$work/files" || fail 'invalid manifest file entries'
{ printf 'MANIFEST.json\n'; cut -f1 "$work/files"; } | sort > "$work/manifest-files"
[ "$reuse_current" = true ] || cmp -s "$work/archive-files" "$work/manifest-files" || fail 'archive files do not match manifest'
if [ "$reuse_current" = true ]; then
  payload=$prefix/releases/$version
else
  payload=$work/payload
  mkdir "$payload"
  tar -xzf "$work/$filename" -C "$payload"
  cmp -s "$work/MANIFEST.json" "$payload/MANIFEST.json" || fail 'archive manifest mismatch'
fi
verify_files() {
  links=$(find "$1" -type l -print) || fail 'cannot check release for symlinks'
  [ -z "$links" ] || fail 'release contains a symlink'
  awk -F '\t' '{print $2 "  " $1}' "$work/files" > "$work/file-sums"
  (cd "$1" && shasum -a 256 -c "$work/file-sums" > "$work/verify.log" 2>&1) ||
    fail "file checksum mismatch (release payload): $(awk '/: FAILED/ {sub(/: FAILED.*/,""); print; exit}' "$work/verify.log")"
}
verify_files "$payload"
read_retired_skills "$payload/standards/retired-layers.json"
# Validate the entire catalog before activation, hooks or client writes.
json_fields "$payload/skills/catalog.json" "$work/catalog.tsv" true
awk -F '\t' '
  $1=="" {if($2!="object") exit 1; next}
  $1=="schema" {if($2!="1" || $3!="scalar") exit 1; schema++; next}
  $1=="roots" {if($2!="object") exit 1; next}
  $1=="roots.claude" || $1=="roots.agents" {if($2!="array") exit 1; next}
  $1 ~ /^roots\.(claude|agents)\.[0-9]+$/ {
    split($1,k,"."); if($3!="string" || $2 !~ /^[A-Za-z0-9][A-Za-z0-9_-]*$/ || seen[k[2],$2]++) exit 1
    counts[k[2]]++; print k[2] "\t" $2; next
  }
  {exit 1}
  END {if(schema!=1 || !counts["claude"] || !counts["agents"]) exit 1}
' "$work/catalog.tsv" > "$work/catalog" || fail 'invalid skill catalog'
while IFS="$(printf '\t')" read -r client name; do
  [ -f "$payload/skills/golem-powers/$name/SKILL.md" ] || fail "skill catalog entry has no SKILL.md: $name"
done < "$work/catalog"
load_release_pins() {
  pins_complete=true
  pins_dir=$prefix/release-pins
  : > "$work/release-pins"
  if [ -L "$pins_dir" ] || { [ -e "$pins_dir" ] && [ ! -d "$pins_dir" ]; }; then
    printf 'golems install: warning: release-pins must be a directory\n' >&2
    pins_complete=false
    return
  fi
  if [ -d "$pins_dir" ] && ! { [ -r "$pins_dir" ] && [ -x "$pins_dir" ]; }; then
    printf 'golems install: warning: release-pins directory is unreadable\n' >&2
    pins_complete=false
    return
  fi
  for pin in "$pins_dir"/*.pin; do
    [ -e "$pin" ] || [ -L "$pin" ] || continue
    pin_name=${pin##*/}
    if [ -L "$pin" ] || [ ! -f "$pin" ] || ! pin_entry=$(LC_ALL=C awk -F '\t' '
      NR!=1 || NF!=3 || $1 !~ /^[0-9][0-9][0-9][0-9]\.[0-9][0-9]\.[0-9][0-9]-[0-9a-f]+$/ || length($1)!=18 ||
        $2 !~ /^[A-Za-z0-9][A-Za-z0-9._-]*$/ {exit 1}
      {gsub(/[^ -~]/, "", $3); if ($3 !~ /[^ ]/) exit 1; print $1 "\t" $2 ": " $3}
      END {if(NR!=1) exit 1}
    ' "$pin" 2>/dev/null); then
      printf 'golems install: warning: invalid release pin %s\n' "$pin_name" >&2
      pins_complete=false
      continue
    fi
    pin_version=${pin_entry%%"$(printf '\t')"*}
    if [ ! -d "$prefix/releases/$pin_version" ] || [ -L "$prefix/releases/$pin_version" ]; then
      printf 'golems install: warning: release pin %s names uninstalled release %s\n' "$pin_name" "$pin_version" >&2
      continue
    fi
    printf '%s\n' "$pin_entry" >> "$work/release-pins"
  done
}
pin_reasons() {
  awk -F '\t' -v version="$1" '$1==version {printf "%s%s", sep, $2; sep="; "}' "$work/release-pins"
}
build_history() {
  # Most recent activation first. Read every input successfully before publishing.
  : > "$work/versions"
  [ -z "$1" ] || printf '%s\n' "$1" >> "$work/versions"
  [ ! -f "$prefix/release-history" ] || awk '1' "$prefix/release-history" >> "$work/versions"
  [ "$#" -lt 2 ] || cut -f2 "$2" >> "$work/versions"
  awk 'length($0)!=18 || !/^[0-9][0-9][0-9][0-9]\.[0-9][0-9]\.[0-9][0-9]-[0-9a-f]+$/ {exit 1}
       !seen[$0]++' "$work/versions" > "$work/history" || fail 'invalid release history'
}
cancel_prune() {
  active=''
  case "$installed_release" in "$prefix/releases/"*) active=${installed_release##*/} ;; esac
  build_history "$active" "$prefix/release-prune-plan"
  : > "$work/release-history"
  while IFS= read -r old; do
    generation=$prefix/releases/$old
    [ ! -L "$generation" ] || fail 'refusing to prune a release symlink'
    [ ! -d "$generation" ] || printf '%s\n' "$old" >> "$work/release-history"
  done < "$work/history"
  # Even if pins are repaired before an interrupted cancellation resumes,
  # replay must only restore history. No old deletion can still be pending.
  if [ -s "$work/release-history" ]; then
    awk '{print "keep\t" $0}' "$work/release-history" > "$work/keep"
    atomic_move "$work/keep" "$prefix/release-prune-plan"
  fi
  atomic_move "$work/release-history" "$prefix/release-history"
  rm "$prefix/release-prune-plan"
}
replay_prune() {
  [ -f "$prefix/release-prune-plan" ] || return 0
  # Validate the whole journal before any deletion, including on a retry.
  # Validate bytes in a fixed locale, including plans written by earlier installers.
  LC_ALL=C awk -F '\t' '
    (NF!=2 && !(NF==3 && $1=="keep" && $3!="" && $3 !~ /[[:cntrl:]]/)) ||
    ($1!="keep" && $1!="prune") || length($2)!=18 ||
    $2 !~ /^[0-9][0-9][0-9][0-9]\.[0-9][0-9]\.[0-9][0-9]-[0-9a-f]+$/ || seen[$2]++ {exit 1}
    END {if(!NR) exit 1}
  ' "$prefix/release-prune-plan" || fail 'invalid release prune plan'
  if [ "$pins_complete" = false ]; then
    cancel_prune
    return
  fi
  prune_hook_source=''
  if [ -f "$HOME/.claude/hooks/golems-hooks-release.json" ]; then
    json_fields "$HOME/.claude/hooks/golems-hooks-release.json" "$work/prune-hooks.tsv"
    prune_hook_source=$(awk -F '\t' '$1=="source" {print $2}' "$work/prune-hooks.tsv")
  fi
  active_release=$(CDPATH='' cd -P "$prefix/current" 2>/dev/null && pwd) || active_release=''
  : > "$work/release-history"
  # Resolve all pins before the first removal. A later lookup can fail too.
  : > "$work/prune"
  while IFS="$(printf '\t')" read -r action old reason; do
    generation=$prefix/releases/$old
    if [ "$action" = keep ] || [ "$preserve_releases" = true ] || [ "$old" = "$version" ] ||
      [ "$generation" = "$active_release" ] || [ "$generation" = "$installed_release" ] ||
      [ "$generation" = "$running_release" ] || [ "$generation" = "$prune_hook_source" ]; then
      printf '%s\n' "$old" >> "$work/release-history"
      continue
    fi
    reason=$(pin_reasons "$old") || fail "cannot check release pins for $old"
    if [ -n "$reason" ]; then
      printf '%s\n' "$old" >> "$work/release-history"
    else
      printf '%s\n' "$old" >> "$work/prune"
    fi
  done < "$prefix/release-prune-plan"
  while IFS= read -r old; do
    generation=$prefix/releases/$old
    [ ! -L "$generation" ] || fail 'refusing to prune a release symlink'
    rm -rf "$generation" # Already-absent generations are safe to replay.
  done < "$work/prune"
  atomic_move "$work/release-history" "$prefix/release-history"
  rm "$prefix/release-prune-plan"
}
# Recovery is independent of activation and runs on already-current retries too.
load_release_pins
if [ "$pins_complete" = false ]; then
  printf 'golems install: old releases kept because release pins could not be read\n' >&2
fi
replay_prune
destination=$prefix/releases/$version
if [ -e "$destination" ] || [ -L "$destination" ]; then
  [ -d "$destination" ] && [ ! -L "$destination" ] || fail 'existing release is not a directory'
  cmp -s "$work/MANIFEST.json" "$destination/MANIFEST.json" || fail 'existing release manifest mismatch'
  verify_files "$destination"
else
  for mode in 0644 0755; do
    awk -F '\t' -v mode="$mode" '$3==mode {print $1}' "$work/files" > "$work/modes"
    [ ! -s "$work/modes" ] || (cd "$work/payload" && xargs -n 100 chmod "$mode" < "$work/modes")
  done
  mv "$work/payload" "$destination"
fi
[ -f "$destination/scripts/release/install.sh" ] || fail 'release payload is missing scripts/release/install.sh'
# A switch can stop between publishing current and its receipt. Only
# use_current verified both. Otherwise finish activation from the payload.
already=$reuse_current
if [ "$already" = false ] || [ "$replace" = true ]; then
  for cli in pr-watch golems-cli; do
    [ ! -e "$prefix/bin/$cli" ] || [ -f "$prefix/bin/$cli" ] || fail "invalid CLI path: $cli"
  done
fi
# Client hooks stay pinned to verified releases. Fail before other host writes
# if a client receipt cannot be interpreted or its runtime is unavailable.
firecrawl_down=false
firecrawl_unconfirmed=false
has_design_skills() {
  design_root=$(CDPATH='' cd -P "$HOME" && pwd)/.golems/vendor/design-skills
  for entry in "$HOME/.claude/skills/"* "$HOME/.codex/skills/"* "$HOME/.cursor/skills/"*; do
    [ -L "$entry" ] || continue
    target=$(CDPATH='' cd -P "$entry" 2>/dev/null && pwd) || target=$(readlink "$entry") || continue
    case "$target" in "$design_root/"*) return 0 ;; esac
  done
  return 1
}
finish_install() {
  design_status=0
  if [ "$refresh_design" = true ]; then
    skills=$prefix/current/skills/golem-powers
    set -- bun "$skills/golem-install/scripts/repoint-skills.mjs" --source "$skills" --vendor-skills
    if ! { "$@" && "$@" --apply; } >/dev/null; then
      printf 'release installed, but design skills were not refreshed. Run bun "%s" --source "%s" --vendor-skills --apply\n' "$2" "$skills" >&2
      design_status=80
    fi
  fi
  if [ "$firecrawl_unconfirmed" = true ]; then
    printf '%s\n' 'installed, but Firecrawl departure unfinished; no replacement confirmed' >&2
    exit 79
  fi
  if [ "$firecrawl_down" = true ]; then
    printf '%s\n' 'installed, but Firecrawl is down' >&2
    exit 78
  fi
  return "$design_status"
}
hook_source='' hook_receipt=$HOME/.claude/hooks/golems-hooks-release.json
if [ "$already" = false ] && { [ -e "$hook_receipt" ] || [ -L "$hook_receipt" ]; }; then
  [ ! -L "$HOME/.claude/hooks" ] && [ ! -L "$hook_receipt" ] && [ -f "$hook_receipt" ] || fail 'client hook receipt must be a regular file in a regular hooks directory'
  json_fields "$hook_receipt" "$work/hooks.tsv"
  [ "$(awk -F '\t' '$1=="private_gate" {print $2}' "$work/hooks.tsv")" = 'skipped (client host)' ] || fail 'invalid client hook receipt'
  hook_source=$(awk -F '\t' '$1=="source" {print $2}' "$work/hooks.tsv")
  case "$hook_source" in /*) ;; *) fail 'invalid client hook source' ;; esac
  command -v node >/dev/null 2>&1 || fail 'client hook update requires node; previous release and hooks retained'
  awk '/^export const CLIENT_INSTALL_PROTOCOL = 1;/ {ok=1} END {exit !ok}' "$destination/scripts/hooks/release-hooks.mjs" || fail 'client hook update requires rollback protocol 1; previous release and hooks retained'
  read_current
  [ ! -f "$prefix/release.json" ] || cp -p "$prefix/release.json" "$work/previous-release.json"
  if [ "$already" = false ]; then
    printf '{"version":"%s","commit":"%s","channel":"%s","installed_at":"%s","tarball_sha256":"%s","manifest_sha256":"%s"}\n' "$version" "$commit" "$channel" "$(date -u +%Y-%m-%dT%H:%M:%SZ)" "$tarball_sha256" "$manifest_sha256" > "$work/release.json"
    ln -s "releases/$version" "$work/current"
    hooks_pending=true
    atomic_move "$work/current" "$prefix/current"
    atomic_move "$work/release.json" "$prefix/release.json"
  fi
  if GOLEMS_FIRECRAWL_EXIT=1 node "$prefix/current/scripts/hooks/install-hooks.mjs" --host client --source "$prefix/current" --apply; then
    :
  else
    case $? in
      78) firecrawl_down=true ;;
      79) firecrawl_unconfirmed=true ;;
      *) fail 'client hook reinstallation failed; restoring previous release and hooks' ;;
    esac
  fi
  hooks_pending=false
fi
# Check additions before switching current, but retire links only afterwards.
# A payload without split phases needs the running installer's rules for this upgrade.
link_phase=all
if [ "$already" = false ] && [ -z "$hook_source" ] && [ -L "$prefix/current" ]; then
  link_phase=add
fi
run_links() {
if awk -v phase="$1" '/^# GOLEMS_LINK_PHASE_PROTOCOL=1$/ {legacy=1}
    /^# GOLEMS_SPLIT_LINK_PHASES=1$/ {split_ok=1}
    END {exit !(split_ok || (legacy && phase=="all"))}' "$destination/scripts/release/install.sh"; then
  GOLEMS_INSTALL_PHASE=reconcile-skills sh "$destination/scripts/release/install.sh" "$prefix" "$work" "$replace" "$1"
else
  reconcile_skills "$1"
fi
}
refresh_design=false
if has_design_skills; then
  refresh_design=true
  # Vendor mode refuses the default Codex symlink to the shared agents root.
  if [ ! -e "$HOME/.codex/skills" ] && [ ! -L "$HOME/.codex/skills" ]; then
    mkdir -p "$HOME/.codex/skills"
  fi
fi
run_links "$link_phase"
if [ "$already" = true ] && [ -f "$hook_receipt" ] &&
    [ -f "$destination/scripts/hooks/firecrawl-services.mjs" ]; then
  if ! command -v node >/dev/null 2>&1; then
    # A hook receipt alone does not imply a Firecrawl install. Match firecrawlLayout's job names.
    for job in serve mcp watch; do
      [ ! -f "$HOME/Library/LaunchAgents/com.golems.firecrawl-$job.plist" ] || fail 'Firecrawl readiness check requires node on PATH'
    done
  elif node "$destination/scripts/hooks/firecrawl-services.mjs"; then
    :
  else
    status=$?
    if [ "$status" = 78 ]; then
      firecrawl_down=true
    else
      printf 'installed, but readiness check failed (exit %s)\n' "$status" >&2
      exit "$status"
    fi
  fi
fi
# Publication can stop after the receipt, even on hosts without client hooks.
finish_update=false
if [ "$already" = true ] &&
    ! awk -v v="$version" 'NR==1 {seen=($0==v)} END {exit !seen}' "$prefix/release-history" 2>/dev/null; then
  finish_update=true
fi
if [ "$already" = true ] && [ "$replace" = false ] && [ "$finish_update" = false ]; then
  if [ "$pins_complete" = false ]; then
    build_history "$version"
    atomic_move "$work/history" "$prefix/release-history"
  fi
  printf 'golems %s already current\ncommit: %s\ntarball sha256: %s\n' "$version" "$commit" "$tarball_sha256"
  finish_install
  exit 0
fi
for cli in pr-watch golems-cli; do
  [ ! -e "$prefix/bin/$cli" ] || [ -f "$prefix/bin/$cli" ] || fail "invalid CLI path: $cli"
  cat > "$work/$cli" <<'WRAPPER'
#!/bin/sh
set -eu
prefix=$(CDPATH='' cd -P "$(dirname "$0")/.." && pwd)
case "$(basename "$0")" in
  pr-watch) exec "$prefix/current/scripts/pr-watch" "$@" ;;
  golems-cli)
    if [ "${1-}" = update ]; then shift; exec sh "$prefix/current/scripts/release/install.sh" --prefix "$prefix" "$@"; fi
    exec bun "$prefix/current/packages/golem-skills/src/index.ts" "$@" ;;
esac
WRAPPER
  chmod 755 "$work/$cli"; atomic_move "$work/$cli" "$prefix/bin/$cli"
done
if [ "$already" = false ] && [ -z "$hook_source" ]; then
  printf '{"version":"%s","commit":"%s","channel":"%s","installed_at":"%s","tarball_sha256":"%s","manifest_sha256":"%s"}\n' "$version" "$commit" "$channel" "$(date -u +%Y-%m-%dT%H:%M:%SZ)" "$tarball_sha256" "$manifest_sha256" > "$work/release.json"
  ln -s "releases/$version" "$work/current"
  atomic_move "$work/current" "$prefix/current"
  atomic_move "$work/release.json" "$prefix/release.json"
fi
if [ "$link_phase" = add ]; then run_links retire; fi
if [ "$pins_complete" = false ]; then
  build_history "$version"
  atomic_move "$work/history" "$prefix/release-history"
elif [ "$already" = false ] || [ "$finish_update" = true ]; then
  build_history "$version"
  : > "$work/release-prune-plan"
  retained=0
  while IFS= read -r old; do
    retained=$((retained + 1))
    reason=$(pin_reasons "$old") || fail "cannot check release pins for $old"
    if [ -n "$reason" ]; then
      printf 'keep\t%s\t%s\n' "$old" "$reason" >> "$work/release-prune-plan"
    elif [ "$preserve_releases" = true ] || [ "$retained" -le 3 ] || [ "$prefix/releases/$old" = "$hook_source" ]; then
      printf 'keep\t%s\n' "$old" >> "$work/release-prune-plan"
    else
      printf 'prune\t%s\n' "$old" >> "$work/release-prune-plan"
    fi
  done < "$work/history"
  atomic_move "$work/release-prune-plan" "$prefix/release-prune-plan"
  replay_prune
fi
# shellcheck disable=SC2016 # The PATH hint intentionally prints a literal $PATH.
case :${PATH-}: in *:"$prefix/bin":*) ;; *) printf 'Add to PATH: export PATH="%s/bin:$PATH"\n' "$prefix" ;; esac
printf 'golems %s installed (%s)\ncommit: %s\ntarball sha256: %s\n' "$version" "$channel" "$commit" "$tarball_sha256"
finish_install || : # The release is active: it gets its receipt before exit 80 below.
receipt_writer=$prefix/current/scripts/skills-sync-receipt.mjs
if command -v node >/dev/null 2>&1 && [ -f "$receipt_writer" ]; then
  if ! node "$receipt_writer" emit release-channel auto "$prefix/current" "$prefix"; then
    printf '%s\n' 'SKILLS-SYNC RECEIPT FAILED (install succeeded)' >&2
  fi
else
  printf '%s\n' 'skills-sync receipt: unavailable (node or writer missing)'
fi
return "$design_status"
}
reconcile_skills() {
in_catalog() {
  listed=$(awk -v name="$1" '$0==name {print "yes"; exit}' "$work/client-catalog") || {
    printf 'golems install: cannot check skill catalog for %s\n' "$1" >&2
    exit 1
  }
  [ -n "$listed" ]
}
link_skill() {
  link=$1 target=$2 adopted_sync=false
  if [ -L "$link" ]; then
    old=$(readlink "$link"); [ "$old" != "$target" ] || return 0
    resolved=$(resolve_skill_link "$link") || { printf 'Keeping unresolved link %s -> %s\n' "$link" "$old"; return 0; }
    case "$resolved" in "$prefix/releases/"*) ;;
      "$prefix/skills/golem-powers/"*) adopted_sync=true ;;
      *) if is_golems_checkout_skill "$resolved"; then
        if [ "$replace" = false ]; then printf 'Keeping checkout link %s; use --replace-checkout-links\n' "$link"; return 0; fi
      else printf 'Keeping existing link %s -> %s\n' "$link" "$old"; return 0; fi ;;
    esac
  elif [ -e "$link" ]; then printf 'Keeping existing path %s\n' "$link"; return 0; fi
  ln -s "$target" "$work/skill-link"
  atomic_move "$work/skill-link" "$link"
  if [ "$adopted_sync" = true ]; then printf 'Adopted golems-sync link %s -> %s\n' "$link" "$target"; fi
  if [ "${3-false}" = true ]; then printf 'Linked %s -> %s\n' "$link" "$target"; fi
}
is_golems_checkout_skill() (
  checkout=${1%/skills/*}
  case "$checkout" in
    */golems) exit 0 ;;
    */golems/.worktrees/*)
      worktree=${checkout##*/golems/.worktrees/}
      case "$worktree" in ''|*/*) exit 1 ;; *) exit 0 ;; esac ;;
    *) exit 1 ;;
  esac
)
# Resolve relative links and checkout aliases before deciding who owns them.
# Dangling paths are normalized too, so stale links can be migrated safely.
resolve_skill_link() (
  path=$1 hops=0
  while :; do
    parent=$(dirname "$path") base=$(basename "$path")
    while [ ! -d "$parent" ]; do
      [ ! -L "$parent" ] && [ "$parent" != / ] || exit 1
      base=$(basename "$parent")/$base; parent=$(dirname "$parent")
    done
    parent=$(CDPATH='' cd -P "$parent" && pwd) || exit 1
    path=$(printf '%s/%s\n' "$parent" "$base" | awk -F / '{n=0; for(i=1;i<=NF;i++) if($i=="..") {if(n) n--} else if($i!="" && $i!=".") parts[++n]=$i; for(i=1;i<=n;i++) printf "/%s",parts[i]; print ""}')
    if [ ! -L "$path" ]; then
      if [ -d "$path" ]; then CDPATH='' cd -P "$path" && pwd; else printf '%s\n' "$path"; fi
      exit
    fi
    hops=$((hops + 1)); [ "$hops" -le 40 ] || exit 1
    target=$(readlink "$path") || exit 1
    case "$target" in /*) path=$target ;; *) path=$(dirname "$path")/$target ;; esac
  done
)
is_retired_skill() { [ -n "$(awk -v name="$1" '$0==name {print "yes"; exit}' "$work/retired-skills")" ]; }
# A retired layer's link goes from any golems checkout too, whatever its folder is called: the
# checkout proves itself by two files. Every other target is somebody's own.
is_retired_checkout_link() {
  is_retired_skill "$1" || return 1
  checkout=${2%/skills/golem-powers/"$1"}
  [ "$checkout" != "$2" ] && [ -f "$checkout/skills/catalog.json" ] && [ -f "$checkout/scripts/release/install.sh" ]
}
for client in .claude .agents; do
  mkdir -p "$HOME/$client/skills"
  awk -F '\t' -v client="${client#.}" '$1==client {print $2}' "$work/catalog" > "$work/client-catalog"
  for link in "$HOME/$client/skills/"*; do
    [ "${1-all}" != add ] || break
    name=$(basename "$link")
    if [ ! -L "$link" ]; then
      if [ -e "$link" ] && is_retired_skill "$name"; then printf 'Keeping existing path %s\n' "$link"; fi
      continue
    fi
    in_catalog "$name" && continue
    resolved=$(resolve_skill_link "$link") || resolved=''
    case "$resolved" in
      "$prefix/releases/"*) rm "$link"; printf 'Removed retired release link %s\n' "$link" ;;
      "$prefix/skills/golem-powers/"*) rm "$link"; printf 'Removed retired golems-sync link %s\n' "$link" ;;
      *) if is_retired_checkout_link "$name" "$resolved"; then rm "$link"; printf 'Removed retired layer link %s\n' "$link"
        elif is_retired_skill "$name"; then printf 'Keeping existing link %s -> %s\n' "$link" "$(readlink "$link")"; fi ;;
    esac
  done
  [ "${1-all}" != retire ] || continue
  while IFS= read -r name; do
    link_skill "$HOME/$client/skills/$name" "$prefix/current/skills/golem-powers/$name"
  done < "$work/client-catalog"
done
agents_skills=$(CDPATH='' cd -P "$HOME/.agents/skills" && pwd)
# This install links nothing here, but a forwarding link ends once the agents link it named is gone.
for link in "$HOME/.gemini/config/skills/"*; do
  name=$(basename "$link")
  [ "${1-all}" != add ] && [ -L "$link" ] && [ ! -e "$link" ] && is_retired_skill "$name" || continue
  resolved=$(resolve_skill_link "$link") || continue
  [ "$resolved" = "$agents_skills/$name" ] || continue
  rm "$link"; printf 'Removed retired layer link %s\n' "$link"
done
mkdir -p "$HOME/.codex"
if [ ! -e "$HOME/.codex/skills" ] && [ ! -L "$HOME/.codex/skills" ]; then ln -s "$HOME/.agents/skills" "$HOME/.codex/skills"
elif [ -d "$HOME/.codex/skills" ] && [ ! -L "$HOME/.codex/skills" ]; then
  awk -F '\t' '$1=="agents" {print $2}' "$work/catalog" > "$work/client-catalog"
  for link in "$HOME/.codex/skills/"* "$HOME/.codex/skills/".[!.]* "$HOME/.codex/skills/"..?*; do
    [ "${1-all}" != add ] || break
    [ -e "$link" ] || [ -L "$link" ] || continue
    name=$(basename "$link")
    in_catalog "$name" && continue
    case "$name" in .*) ;; *)
      if [ -L "$link" ] && is_retired_skill "$name"; then
        resolved=$(resolve_skill_link "$link") || resolved=''
        remove_retired=false
        case "$resolved" in "$prefix/releases/"*) remove_retired=true ;;
          # A forwarding link ends here once the agents link it named is gone.
          "$agents_skills/$name") [ -e "$resolved" ] || remove_retired=true ;;
          *) ! is_retired_checkout_link "$name" "$resolved" || remove_retired=true ;;
        esac
        if [ "$remove_retired" = true ]; then
          rm "$link"; printf 'Removed retired layer link %s\n' "$link"; continue
        fi
      elif [ -L "$link" ] && target=$(readlink "$link") && [ "$target" = "$HOME/.agents/skills/$name" ]; then
        remove_retired=false
        if [ ! -e "$link" ]; then remove_retired=true
        else
          resolved=$(resolve_skill_link "$link") || resolved=''
          case "$resolved" in "$prefix/releases/"*) remove_retired=true ;; esac
        fi
        if [ "$remove_retired" = true ]; then
          rm "$link"; printf 'Removed retired release link %s\n' "$link"; continue
        fi
      fi ;;
    esac
    printf 'Keeping existing path %s\n' "$link"
  done
  [ "${1-all}" != retire ] || return 0
  while IFS= read -r name; do
    link_skill "$HOME/.codex/skills/$name" "$HOME/.agents/skills/$name" true
  done < "$work/client-catalog"
elif [ "$(readlink "$HOME/.codex/skills" 2>/dev/null || :)" != "$HOME/.agents/skills" ]; then printf 'Keeping existing Codex skills path %s\n' "$HOME/.codex/skills"; fi
}
# GOLEMS_LINK_PHASE_PROTOCOL=1
# GOLEMS_SPLIT_LINK_PHASES=1
# Internal phase: the parent holds the lock and has verified payload and catalog.
if [ "${GOLEMS_INSTALL_PHASE-}" = reconcile-skills ]; then
  set -eu
  prefix=$1 work=$2 replace=$3
  select_atomic_move
  # The older parent can only rmdir an empty lock. Consume the hook's
  # empty markers before any link operation can exit under set -e.
  outage=''
  for name in firecrawl-down firecrawl-unconfirmed; do
    marker=$prefix/.install-lock/$name
    if [ ! -L "$marker" ] && [ -f "$marker" ] && [ ! -s "$marker" ]; then
      rm "$marker"
      outage=$name
    fi
  done
  # An older parent does not know the list, so this phase reads its own release's.
  read_retired_skills "$(dirname "$0")/../../standards/retired-layers.json"
  reconcile_skills "${4-all}"
  if [ "$outage" = firecrawl-unconfirmed ]; then
    printf '%s\n' 'installed, but Firecrawl departure unfinished; no replacement confirmed' >&2
    exit 79
  fi
  if [ "$outage" = firecrawl-down ]; then
    printf '%s\n' 'installed, but Firecrawl is down' >&2
    exit 78
  fi
else
  main "$@"
fi
