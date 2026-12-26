#!/bin/sh
# Keep the chosen interpreter isolated; Codex needs stderr with exit 2.
gate=$1
python=$2
# A release can switch while the interpreter is starting. Resolve the
# directory in a subshell so the caller's working directory stays intact.
hooks=$(CDPATH='' cd -P "${0%/*}" 2>/dev/null && pwd -P)
adapter=$hooks/$3
shift 3

# Keep diagnostics independent of both the pinned Python and the release.
# A failure to record a line must never change the decision or delay it past
# the host timeout. Only fixed labels and numbers cross this boundary.
record_failure() {
  case "$HOME" in /*) ;; *) return ;; esac
  case "$gate" in
    tmp-block|git-guardian|heredoc-guard|human-confirm|m1-window-gate|merge-gate|secret-read-guard|secret-result-guard|permission-request) hook=$gate ;;
    *) hook=unknown ;;
  esac
  /usr/bin/env -i /usr/bin/perl -e '
    use Fcntl qw(:DEFAULT :flock O_NOFOLLOW);
    alarm 1;
    umask 0077;
    my ($home, $hook, $cause, $code, $start) = @ARGV;
    my $now = time;
    my $seconds = $now - $start;
    my ($load) = qx(/usr/bin/uptime) =~ /load averages?:\s*([0-9]+(?:\.[0-9]+)?)/;
    $load //= "null";
    my $line = qq({"time":$now,"hook":"$hook","cause":"$cause","exit":$code,"seconds":$seconds,"load":$load}\n);
    mkdir "$home/.claude";
    mkdir "$home/.claude/logs";
    my $path = "$home/.claude/logs/codex-gate.jsonl";
    sysopen(my $lock, "$path.lock", O_CREAT|O_WRONLY|O_NOFOLLOW|O_NONBLOCK) or exit;
    flock($lock, LOCK_EX) or exit;
    if (-f $path && (-s $path) + length($line) > 1024 * 1024) {
      rename($path, "$path.1") or exit;
    }
    sysopen(my $log, $path, O_CREAT|O_WRONLY|O_APPEND|O_NOFOLLOW|O_NONBLOCK) or exit;
    syswrite($log, $line) if -f $log;
  ' "$HOME" "$hook" "$1" "$code" "$started" </dev/null >/dev/null 2>&1
}

started=$(/bin/date +%s)
{
  if [ -n "$hooks" ]; then
    output=$("$python" -I -B "$adapter" "$gate" "$@")
    code=$?
  else
    code=127
  fi
} 2>/dev/null
case "$code" in
  0)
    # The adapter catches its own deadline and child failures. These are
    # successful JSON denials. Observe their fixed reasons, never rewrite them.
    prefix="{\"hookSpecificOutput\":{\"hookEventName\":\"PreToolUse\",\"permissionDecision\":\"deny\",\"permissionDecisionReason\":\"Blocked: a golems safety check couldn't run. It"
    case "$output" in
      "$prefix ran out of time."*) record_failure "out of time" ;;
      "$prefix could not start."*) record_failure "could not start" ;;
      "$prefix gave no answer."*) record_failure "no answer" ;;
      "$prefix crashed."*) record_failure "crashed" ;;
    esac
    case "$output" in
      *[![:space:]]*) printf '%s\n' "$output"; exit 0 ;;
    esac
    cause="no answer" ;;
  124|142) cause="out of time" ;; # timeout or SIGALRM
  126|127) cause="could not start" ;;
  *)
    if [ ! -f "$adapter" ] || [ ! -r "$adapter" ]; then
      cause="could not start"
    else
      cause="crashed"
    fi ;;
esac

record_failure "$cause"

case "$cause" in
  "could not start") reason="Blocked: a golems safety check could not start. Ask the lead to reinstall the hooks." ;;
  "out of time") reason="Blocked: a golems safety check ran out of time. Please run the same call once more." ;;
  "no answer") reason="Blocked: a golems safety check gave no answer. Report this to the lead." ;;
  crashed) reason="Blocked: a golems safety check crashed. Report this to the lead." ;;
esac
if [ "$gate" = secret-result-guard ]; then
  # A missing/broken PostToolUse checker must not hide the original result.
  printf '%s\n' '{}'
  exit 0
fi
if [ "$gate" = permission-request ]; then
  # Only fixed text goes into the denial, even if the adapter printed a partial answer.
  printf '{"hookSpecificOutput":{"hookEventName":"PermissionRequest","decision":{"behavior":"deny","message":"This session runs unattended. Delete one named file at a time, or leave scratch and list it for your lead. %s"}}}\n' "$reason"
  exit 0
fi
printf '%s\n' "$reason" >&2
exit 2
