import { spawnSync } from 'node:child_process';
import { randomBytes } from 'node:crypto';
import { existsSync } from 'node:fs';
import { fileURLToPath } from 'node:url';
const root = fileURLToPath(new URL('../../', import.meta.url));
// How a child ended, always concrete: with stdio inherited stderr is null, so name the exit code or signal.
function outcome(r) { return r.error ? r.error.message : r.signal ? `signal ${r.signal}` : `exit ${r.status}`; }
function run(binary, args, options = {}) {
  const r = spawnSync(binary, args, { encoding: 'utf8', cwd: root, ...options });
  if (r.status !== 0) {
    const stderr = (r.stderr ?? '').trim();
    throw new Error(`${binary} failed (${outcome(r)})${stderr ? ': ' + stderr : ''}`);
  }
  return (r.stdout ?? '').trim();
}
const lastLine = text => (text ?? '').trim().split('\n').at(-1) ?? '';
const sleep = ms => Atomics.wait(new Int32Array(new SharedArrayBuffer(4)), 0, 0, Math.max(1, Math.round(ms)));
// Poll until check(deadline) returns a value or the deadline passes. The interval is 1/30 of the wait, at most 30 s,
// so the default 15 min release wait checks every 30 s and a test's tiny wait still checks more than once.
function waitFor(minutes, label, check) {
  const start = Date.now(), deadline = start + minutes * 60_000, interval = Math.min(30_000, (minutes * 60_000) / 30);
  for (let attempt = 1; ; attempt++) {
    const value = check(deadline);
    if (value !== undefined) return value;
    if (Date.now() >= deadline) return undefined;
    const waited = ((Date.now() - start) / 60_000).toFixed(1);
    console.log(`post-merge-live: ${typeof label === 'function' ? label() : label} (check ${attempt}, ${waited}/${minutes} min)`);
    sleep(Math.min(interval, Math.max(0, deadline - Date.now())));
    // No check at or past the deadline: its children would get no time and its answer would not count anyway.
    if (Date.now() >= deadline) return undefined;
  }
}
// AIDEV-NOTE: every child inside a wait is killed at that wait's deadline, and an answer that lands after it counts as
// none (Codex r1 #1397: a stalled gh or ssh hung the gate forever, and a late answer was accepted past the deadline).
// Returns the spawnSync result, plus `late` (why it counts as no answer) when the deadline cut it off.
function beforeDeadline(deadline, binary, args, options = {}) {
  const left = deadline - Date.now();
  if (left <= 0) return { late: `${binary} not started: the wait's deadline had passed` };
  const r = spawnSync(binary, args, { encoding: 'utf8', cwd: root, ...options, timeout: left, killSignal: 'SIGKILL' });
  if (r.error?.code === 'ETIMEDOUT') return { ...r, late: `${binary} gave no answer before the deadline (killed after ${(left / 1000).toFixed(1)} s)` };
  if (Date.now() > deadline) return { ...r, late: `${binary} answered after the deadline (answer ignored)` };
  return r;
}
// Calls outside a wait still never hang: one minute is far beyond a healthy gh or ssh answer.
const CALL_TIMEOUT = { timeout: 60_000, killSignal: 'SIGKILL' };
// ConnectTimeout bounds connection setup; ServerAlive kills an established connection that goes silent (~45 s).
const SSH = ['-o', 'BatchMode=yes', '-o', 'ConnectTimeout=10', '-o', 'ServerAliveInterval=15', '-o', 'ServerAliveCountMax=3', 'm1'];
const M1_MIN_FREE_GIB = 32;
// The M1 script's worst-case group stop after the installer ends: TERM, up to 5 s, KILL, up to 5 s, plus slack.
const M1_STOP_MS = 12_000;
// Runs on the M1 (`sh -s -- admission`): free KiB in ~, the reserve file and the heavy-lock holder (last "took" line).
const ADMISSION = `free=$(df -Pk "$HOME" | awk 'NR==2 {print $4}')
printf 'free_kib=%s\\n' "$free"
if [ -e "$HOME/.m1-heavy.next" ]; then printf 'next=%s\\n' "$(tr '\\n' ' ' < "$HOME/.m1-heavy.next" | sed 's/ *$//')"; else echo 'next='; fi
if [ -d "$HOME/.m1-heavy.lock" ]; then
  owner=$(grep ' took ' "$HOME/.m1-heavy.log" 2>/dev/null | tail -n 1)
  printf 'lock=held:%s\\n' "\${owner:-owner unknown}"
else echo 'lock=free'; fi
`;
// Runs on the M1 (`sh -s -- install <lane> <tag> <token> <bound-seconds>`): take the heavy lock (mkdir) and write this
// run's token into it, re-check the reserve file under it, install the tag with the M1's current installer in its own
// process group under a watchdog that signals that whole group after <bound-seconds>, and on any exit stop the group
// (TERM, 5 s grace, KILL) and confirm none of it still runs; only then release the lock, and only while it still holds
// this run's token. Exit 75 = lock raced, 76 = reserved, 77 = no installer, 78 = installer group survived KILL (lock
// kept), 79 = cannot isolate the installer's process group (nothing installed), 124 = bound hit.
// AIDEV-NOTE: the M1 side bounds and cleans up by itself (Codex r1 #1397): a dropped or killed ssh leaves no signal on a
// non-pty session, so the watchdog, not the local side, is what ends an orphaned install and frees the lock. Never
// remove a lock whose owner file is not this run's token.
// AIDEV-NOTE: the installer runs in its own process group (perl setpgrp; dash, Linux's /bin/sh, refuses `set -m` with no
// tty) because a descendant that ignores TERM is reparented once its parent dies and `pgrep -P` can no longer find it,
// while its pgid stays (Codex Sol r2 #1397: the lock was released with that descendant still running). The lock is
// released only after `ps` shows no live process in the group; a process that leaves the group itself (setsid) is beyond this.
const INSTALL = `lane=$2 tag=$3 token=$4 bound=$5 lock="$HOME/.m1-heavy.lock" log="$HOME/.m1-heavy.log" pid='' child='' dog=''
killtree() { for kid in $(pgrep -P "$1" 2>/dev/null); do killtree "$kid" "$2"; done; kill -"$2" "$1" 2>/dev/null; }
# The live (non-zombie) pids in process group $1, space-separated; "ps-failed" when ps cannot answer (fail closed: not empty).
# shellcheck disable=SC2329 # invoked from release (the EXIT trap)
members() {
  out=$(ps -A -o pid= -o pgid= -o stat= 2>/dev/null) || { echo ps-failed; return; }
  printf '%s\\n' "$out" | awk -v g="$1" '$2 == g && $3 !~ /^Z/ {printf "%s%s", s, $1; s=" "}'
}
# Stop process group $1: TERM, up to 5 s grace, KILL, up to 5 s to go. Fails while any member still runs.
# shellcheck disable=SC2329 # invoked from release (the EXIT trap)
stopgroup() {
  [ -n "$(members "$1")" ] || return 0
  kill -TERM -"$1" 2>/dev/null
  n=0; while [ -n "$(members "$1")" ] && [ "$n" -lt 10 ]; do sleep 0.5; n=$((n + 1)); done
  [ -n "$(members "$1")" ] || return 0
  kill -KILL -"$1" 2>/dev/null
  n=0; while [ -n "$(members "$1")" ] && [ "$n" -lt 10 ]; do sleep 0.5; n=$((n + 1)); done
  [ -z "$(members "$1")" ]
}
# shellcheck disable=SC2329 # invoked by the EXIT trap
release() {
  [ -n "$dog" ] && killtree "$dog" TERM
  # Ended before the installer was known to lead its group: KILL it and its children by pid, then check its group too.
  if [ -n "$pid" ] && [ -z "$child" ]; then killtree "$pid" KILL; child=$pid; fi
  if [ -n "$child" ] && ! stopgroup "$child"; then
    left=$(members "$child")
    echo "$lane kept the heavy lock $(date +%H:%M): installer process group $child still running (pids $left) after TERM, KILL" >> "$log"
    echo "installer process group $child still running after TERM, 5 s, KILL (pids $left); heavy lock $lock kept" >&2
    trap - EXIT; exit 78
  fi
  if [ "$(cat "$lock/owner" 2>/dev/null)" = "$token" ]; then
    echo "$lane released $(date +%H:%M)" >> "$log"; rm -f "$lock/owner" "$lock/timedout"; rmdir "$lock"
  fi
}
mkdir "$lock" 2>/dev/null || { echo "heavy lock taken by: $(grep ' took ' "$log" 2>/dev/null | tail -n 1)" >&2; exit 75; }
trap release EXIT
trap 'exit 1' HUP INT TERM PIPE
printf '%s\\n' "$token" > "$lock/owner"
echo "$lane took $(date +%H:%M)" >> "$log"
if [ -s "$HOME/.m1-heavy.next" ] && ! grep -qE -- "(^|[^A-Za-z0-9_-])$lane([^A-Za-z0-9_-]|$)" "$HOME/.m1-heavy.next"; then
  tr '\\n' ' ' < "$HOME/.m1-heavy.next" | sed 's/ *$//' >&2; exit 76
fi
[ -f "$HOME/.golems/current/scripts/release/install.sh" ] || { echo 'no ~/.golems/current/scripts/release/install.sh on the M1' >&2; exit 77; }
command -v perl > /dev/null 2>&1 || { echo 'no perl on the M1: cannot give the installer its own process group; nothing installed' >&2; exit 79; }
# The installer leads a new process group (pgid = its pid = $child) that its descendants keep even when reparented.
perl -e 'setpgrp(0, 0) or die "setpgrp: $!\\n"; exec @ARGV or die "exec: $!\\n"' \\
  sh "$HOME/.golems/current/scripts/release/install.sh" --channel "$tag" < /dev/null &
pid=$! n=0
# Signal the group only once it exists: wait (at most 5 s) until the installer leads it, or has already exited.
until [ "$(ps -o pgid= -p "$pid" 2>/dev/null | tr -d ' ')" = "$pid" ] || ! kill -0 "$pid" 2>/dev/null; do
  n=$((n + 1)); [ "$n" -lt 50 ] || { killtree "$pid" KILL; echo "installer $pid never led its own process group; stopped it" >&2; exit 79; }
  sleep 0.1
done
child=$pid
( sleep "$bound"; : > "$lock/timedout"; kill -TERM -"$child"; sleep 5; kill -KILL -"$child" ) < /dev/null > /dev/null 2>&1 &
dog=$!
wait "$child"; status=$?
if [ -e "$lock/timedout" ]; then echo "install exceeded its \${bound} s bound on the M1; stopped it" >&2; exit 124; fi
exit "$status"
`;
// AIDEV-NOTE: installed-skill-parity compares this checkout (master) with the M1's INSTALLED release, so the merge's own
// release must be on the M1 before the live rows run (golemsgreen-w5, 2026-11-28; #1358's parity FAIL 2/3). Never run the
// rows against a stale M1: every failure here stops the run. The only skip is --no-m1-install "<why>", printed. No env bypass.
function installOnM1(merged, releaseWaitMin, lockWaitMin, installMin) {
  const pr = JSON.parse(run('gh', ['pr', 'view', merged, '--repo', 'EtanHey/golems', '--json', 'state,mergeCommit'], CALL_TIMEOUT));
  const sha = pr.mergeCommit?.oid ?? '';
  if (pr.state !== 'MERGED' || !/^[0-9a-f]{40}$/.test(sha)) throw new Error(`PR #${merged} is not merged (state ${pr.state}, merge commit ${sha || 'none'})`);
  // Release naming (scripts/release/README.md): v<UTC committer date YYYY.MM.DD>-<sha7>.
  const committed = new Date(run('gh', ['api', `repos/EtanHey/golems/commits/${sha}`, '--jq', '.commit.committer.date'], CALL_TIMEOUT));
  if (Number.isNaN(committed.getTime())) throw new Error(`cannot read the committer date of ${sha.slice(0, 8)}`);
  const version = `${committed.toISOString().slice(0, 10).replaceAll('-', '.')}-${sha.slice(0, 7)}`, tag = `v${version}`;
  const assets = [`golems-${version}.tar.gz`, 'MANIFEST.json', 'SHA256SUMS'];
  console.log(`post-merge-live: M1 install: PR #${merged} merged as ${sha.slice(0, 8)}; release ${tag}`);
  let cutoff = '';
  const published = waitFor(releaseWaitMin, `waiting for release ${tag} (3 assets)`, deadline => {
    const r = beforeDeadline(deadline, 'gh', ['release', 'view', tag, '--repo', 'EtanHey/golems', '--json', 'isDraft,assets']);
    cutoff = r.late ? `gh release view: ${r.late}` : '';
    if (r.late || r.status !== 0) return undefined;
    try {
      const release = JSON.parse(r.stdout), names = (release.assets ?? []).map(a => a.name);
      return !release.isDraft && assets.every(name => names.includes(name)) ? true : undefined;
    } catch { return undefined; }
  });
  if (!published) throw new Error(`release ${tag} for ${sha.slice(0, 8)} not published after ${releaseWaitMin} min${cutoff ? ` (${cutoff})` : ''}; live rows not run against a stale M1`);
  // Whole-word match of the lane name: split on characters outside [A-Za-z0-9_-] and compare tokens (no regex built from input).
  const lane = `post-merge-live-pr${merged}`, names = text => text.split(/[^A-Za-z0-9_-]+/).includes(lane);
  // The install has its own bound, separate from the lock wait: the M1's watchdog stops the installer at boundSec, and the
  // local ssh gets a grace on top so the M1 normally reports first; if it never does, ssh is killed (the M1 still cleans up).
  // The grace includes M1_STOP_MS, the M1's own group stop (TERM, 5 s, KILL, 5 s) after the bound, so a stubborn installer
  // is reported as the M1 saw it (124, or 78 with the lock kept) rather than as a lost connection.
  const token = `${lane}-${randomBytes(8).toString('hex')}`, boundSec = Math.max(1, Math.ceil(installMin * 60));
  const graceMs = Math.min(60_000, Math.max(2_000, boundSec * 100)) + M1_STOP_MS, dropped = `the M1's watchdog stops that install within ${installMin} min `
    + 'and releases the heavy lock only while it still holds this run\'s token';
  let held = '';
  cutoff = '';
  const installed = waitFor(lockWaitMin, () => `waiting for the M1 heavy lock (held by "${held}")`, deadline => {
    const probeRun = beforeDeadline(deadline, 'ssh', [...SSH, 'sh', '-s', '--', 'admission'], { input: ADMISSION });
    cutoff = probeRun.late ?? '';
    if (probeRun.late) return undefined;
    if (probeRun.status !== 0) {
      const stderr = (probeRun.stderr ?? '').trim();
      throw new Error(`M1 install blocked: admission probe failed: ssh failed (${outcome(probeRun)})${stderr ? ': ' + stderr : ''}`);
    }
    const answer = (probeRun.stdout ?? '').trim();
    const probe = Object.fromEntries(answer
      .split('\n').filter(line => line.includes('=')).map(line => [line.slice(0, line.indexOf('=')), line.slice(line.indexOf('=') + 1)]));
    const freeGiB = Number(probe.free_kib) / 1048576;
    if (!Number.isFinite(freeGiB)) throw new Error(`M1 install blocked: cannot read free disk in ~ (${probe.free_kib ?? 'no df output'})`);
    if (freeGiB < M1_MIN_FREE_GIB) throw new Error(`M1 install blocked: ${freeGiB.toFixed(1)} GiB free in ~ (need ${M1_MIN_FREE_GIB})`);
    if (probe.next && !names(probe.next)) throw new Error(`M1 install blocked: ~/.m1-heavy.next reserved for "${probe.next}" (not ${lane})`);
    if (probe.lock !== 'free') { held = (probe.lock ?? 'unknown').replace(/^held:/, ''); return undefined; }
    const r = spawnSync('ssh', [...SSH, 'sh', '-s', '--', 'install', lane, tag, token, String(boundSec)],
      { input: INSTALL, encoding: 'utf8', cwd: root, timeout: boundSec * 1000 + graceMs, killSignal: 'SIGKILL' });
    process.stdout.write(r.stdout ?? '');
    const stderr = (r.stderr ?? '').trim();
    if (r.error?.code === 'ETIMEDOUT') throw new Error(`M1 install of ${tag}: no answer from the M1 within ${installMin} min + ${graceMs / 1000} s grace, ssh killed; ${dropped}`);
    if (r.status === 75) { held = stderr.replace(/^heavy lock taken by: /, ''); return undefined; }
    if (r.status === 76) throw new Error(`M1 install blocked: ~/.m1-heavy.next reserved for "${stderr}" (not ${lane})`);
    if (r.status === 78) throw new Error(`M1 install of ${tag}: ${stderr || 'the installer\'s process group survived KILL'}; the M1 kept this run's heavy lock (free it by hand once those pids are gone)`);
    if (r.status === 79) throw new Error(`M1 install blocked: ${stderr || 'cannot isolate the installer\'s process group'}`);
    if (r.status === 124) throw new Error(`M1 install of ${tag} exceeded its ${installMin} min bound; the M1 stopped it and released this run's heavy lock`);
    if (r.status === 255) throw new Error(`M1 install of ${tag} failed (exit 255: ssh lost the M1)${stderr ? ': ' + stderr : ''}; ${dropped}`);
    if (r.status !== 0) throw new Error(`M1 install of ${tag} failed (${outcome(r)})${stderr ? ': ' + stderr : ''}`);
    return true;
  });
  if (!installed) {
    // An earlier probe saw the lock held: that is the reason, even if the last probe got only the deadline's leftovers.
    if (held) throw new Error(`M1 install blocked: heavy lock held by "${held}" after ${lockWaitMin} min${cutoff ? ' (last admission probe cut off at the deadline)' : ''}`);
    if (cutoff) throw new Error(`M1 install blocked: the admission probe was cut off at the ${lockWaitMin} min lock-wait deadline (${cutoff})`);
    throw new Error(`M1 install blocked: heavy lock held by "unknown" after ${lockWaitMin} min`);
  }
  let commit;
  try { commit = JSON.parse(run('ssh', [...SSH, 'cat', '.golems/release.json'], CALL_TIMEOUT)).commit; } catch (error) { throw new Error(`cannot read the M1's ~/.golems/release.json after install: ${error.message}`); }
  if (commit !== sha) throw new Error(`M1 ~/.golems/release.json commit ${commit ?? 'missing'} != merge ${sha}; live rows not run against a stale M1`);
  console.log(`post-merge-live: M1 on ${tag} (release.json commit ${sha.slice(0, 8)} == merge)`);
}
try {
  const options = {};
  const args = process.argv.slice(2);
  const usage = 'expected --merged-pr N --lease-pr N [--lease-repo path] [--no-m1-install "<why>"] [--release-wait-min N] [--m1-lock-wait-min N] [--m1-install-timeout-min N]';
  const flags = ['--merged-pr', '--lease-pr', '--lease-repo', '--no-m1-install', '--release-wait-min', '--m1-lock-wait-min', '--m1-install-timeout-min'];
  for (let i = 0; i < args.length; i += 2) {
    if (!flags.includes(args[i]) || !args[i + 1]?.trim()) throw new Error(usage);
    options[args[i]] = args[i + 1];
  }
  // Every wait is finite and non-zero: an answer after the deadline never counts, so a 0-minute wait could never pass.
  const minutes = (flag, fallback) => {
    if (options[flag] === undefined) return fallback;
    const value = Number(options[flag]);
    if (!Number.isFinite(value) || value <= 0 || value > 120) throw new Error(`${flag} must be a number of minutes above 0, at most 120`);
    return value;
  };
  const releaseWaitMin = minutes('--release-wait-min', 15), lockWaitMin = minutes('--m1-lock-wait-min', 20);
  const installMin = minutes('--m1-install-timeout-min', 15);
  // AIDEV-NOTE: never auto-pick a lease. A borrowed branch that moves mid-receipt denies the token (#1007,
  // FV3 TLA+ LiveReceiptIsolated). Fail closed before any side effect; see docs/architecture/post-merge-live-lease.md.
  // Order: arguments -> lease lookup and validation (read-only gh/git) -> hook install/status -> M1 install of the merge's
  // release (installOnM1) -> live rows. The hook and M1 installs change machines, so they run only after a valid lease exists.
  if (!options['--lease-pr']) throw new Error('--lease-pr is required: pass an open PR you own and will not push during the receipt '
    + '(usage: post-merge-live.sh --merged-pr N --lease-pr <your PR> [--lease-repo <its clean worktree>]; '
    + 'see docs/architecture/post-merge-live-lease.md)');
  if (!/^[1-9]\d*$/.test(options['--merged-pr'] ?? '') || !/^[1-9]\d*$/.test(options['--lease-pr'] ?? '')) throw new Error('PR numbers must be positive integers');
  const pulls = JSON.parse(run('gh', ['pr', 'list', '--repo', 'EtanHey/golems', '--state', 'open', '--limit', '1000', '--json', 'number,headRefName,headRefOid']));
  const trees = run('git', ['worktree', 'list', '--porcelain', '-z']).split('\0\0').map(block => {
    const fields = Object.fromEntries(block.split('\0').filter(Boolean).map(line => { const i = line.indexOf(' '); return [line.slice(0, i), line.slice(i + 1)]; }));
    return fields;
  });
  let lease;
  for (const tree of trees) {
    if (!tree.worktree || (options['--lease-repo'] && tree.worktree !== options['--lease-repo'])) continue;
    const pr = pulls.find(p => tree.branch === 'refs/heads/' + p.headRefName && tree.HEAD === p.headRefOid && String(p.number) === options['--lease-pr']);
    if (pr && run('git', ['-C', tree.worktree, 'rev-parse', 'HEAD']) === pr.headRefOid
      && run('git', ['-C', tree.worktree, 'status', '--porcelain']) === '') { lease = { pr, tree }; break; }
  }
  if (!lease) throw new Error(`no valid lease: PR #${options['--lease-pr']} must be OPEN with a clean local worktree on its branch at its exact head`);
  run('bash', [root + 'scripts/hooks/install-hooks.sh', '--host', 'mbp', '--update', '--apply'], { stdio: 'inherit' });
  const hookStatus = spawnSync('bash', [root + 'scripts/hooks/install-hooks.sh', '--host', 'mbp', '--status'],
    { encoding: 'utf8', cwd: root });
  if ((hookStatus.stdout ?? '').split('\n').some(line => line.includes('codex wiring=') && /\btrust=missing\b/.test(line))) {
    console.log('post-merge-live: BLOCKED — Codex hook trust missing (new or changed hook definitions).');
    console.log('Owner step (Etan, on this Mac): open plain `codex` (no --profile), run /hooks, approve the changed definitions.');
    console.log(`Then re-run: scripts/ratchet/post-merge-live.sh --merged-pr ${options['--merged-pr']} --lease-pr ${options['--lease-pr']}`);
    console.log("No receipt posted, so live-freshness's grace window still applies.");
    process.exit(3);
  }
  if (options['--no-m1-install'] !== undefined) console.log(`post-merge-live: M1 install SKIPPED (--no-m1-install): ${options['--no-m1-install'].trim()}`);
  else installOnM1(options['--merged-pr'], releaseWaitMin, lockWaitMin, installMin);
  // AIDEV-NOTE: a failing live row still posts its receipt (verdict ok:false) before live-rows.sh exits non-zero, and it can
  // also die before posting (exit 2). Either way the receipt URL, freshness and retention still run, then we exit non-zero.
  const findSticky = () => JSON.parse(run('gh', ['api', '--paginate', '--slurp', `repos/EtanHey/golems/issues/${options['--merged-pr']}/comments`])).flat()
    .find(c => c.user?.login === 'EtanHey' && c.body?.split('\n')[0] === '<!-- ratchet-table: golems-ratchet-live -->');
  // Attribution by the sticky's own identity, never by clock (Codex r1 #1368): a retry that dies before posting must not claim it.
  let before; try { before = findSticky() ?? null; } catch { before = undefined; }
  const rows = spawnSync('bash', [root + 'scripts/ratchet/live-rows.sh', '--merged-pr', options['--merged-pr'], '--lease-pr', String(lease.pr.number), '--lease-repo', lease.tree.worktree],
    { cwd: root, stdio: 'inherit', env: { ...process.env, RATCHET_SKILL_CONFIG: process.env.HOME + '/.golems/ratchet/installed-skills.json' } });
  const rowsFailed = rows.status !== 0;
  let receipt;
  try {
    const sticky = findSticky();
    if (!rowsFailed && !sticky?.html_url) throw new Error('posted live comment URL missing');
    const changed = sticky?.html_url && (before === null || sticky.id !== before?.id || sticky.updated_at !== before?.updated_at);
    if (!rowsFailed || (changed && before !== undefined)) receipt = `receipt posted: ${sticky.html_url}`;
    else if (changed) receipt = `receipt ${sticky.html_url} (cannot tell if this run posted it: pre-run lookup failed)`;
    else receipt = sticky?.html_url ? `no receipt posted by this run (last receipt ${sticky.html_url}, updated ${sticky.updated_at ?? 'unknown'})` : 'no receipt posted';
  } catch (error) {
    if (!rowsFailed) throw error;
    receipt = `receipt lookup failed: ${error.message}`;
  }
  console.log(rowsFailed ? receipt : receipt.slice('receipt posted: '.length));
  const freshness = spawnSync('node', [root + 'scripts/ratchet/live-freshness.mjs'], { cwd: root, encoding: 'utf8' });
  const freshLine = lastLine(freshness.stdout) || `no output (${outcome(freshness)})`;
  console.log(freshLine);
  // AIDEV-NOTE: ratchet-run retention runs HERE (master's code, after a merge), never in local-run.sh: the pre-push hook executes
  // a candidate branch's local-run.sh, so a destructive step there ran from an unmerged branch (R14 incident, 2026-11-02).
  // A refusal only warns; the receipt is already posted.
  const prune = root + 'scripts/ratchet/prune-runs.mjs';
  if (existsSync(prune)) {
    const pruned = spawnSync('node', [prune, '--apply'], { cwd: root, encoding: 'utf8' });
    console.log(lastLine(pruned.stdout));
    if (pruned.status !== 0) console.error(`post-merge-live: retention refused (non-fatal): ${(pruned.stderr ?? '').trim() || outcome(pruned)}`);
  }
  if (rowsFailed) throw new Error(`live rows FAILED (${outcome(rows)}); ${receipt}; freshness: ${freshLine}`);
  if (freshness.status !== 0) throw new Error(`freshness failed (${outcome(freshness)}): ${(freshness.stderr ?? '').trim() || freshLine}`);
} catch (error) { console.error(`post-merge-live: ${error.message}`); process.exitCode = 1; }
