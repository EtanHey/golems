"""Same answers, today's path against the helper path, for the real guards.

    python3 -I scripts/tests/guard_helper_parity.py [--old-launcher <file>] [--limit N]

For every command case the guards' own tests hold (guard_helper_cases.py), every Claude
client Bash row runs twice with the same payload, settings, home folder and working folder:
  old - the launcher given by --old-launcher (default: fail-open.py at origin/master);
  new - this tree's installed launcher copy, run whole through its main() and finish(), as
        the hook row runs it (watchdog fork included). A trace around _ask_helper records
        where each answer came from: the helper, or today's path and why.
Exit code, stdout and stderr must be equal. Prints the counts. Throwaway home folder.
"""

import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

# The Claude client Bash rows (manifest.json hosts.client), with the installer's flags.
ROWS = [
    ("git-guardian", ["--fail-closed", "--client", "--budget", "9"], "skills/golem-powers/git-guardian/hooks/pre_tool_use.py", []),
    ("tmp-block", ["--fail-closed", "--client", "--budget", "4"], "skills/golem-powers/tmp-block/hooks/tmp-block-pretooluse.py", []),
    ("human-confirm", ["--fail-closed", "--client", "--budget", "9"], "skills/golem-powers/human-confirm-gate/hooks/human-confirm-pretooluse.py", []),
    ("m1-window", [], "skills/golem-powers/m1-window-gate/hooks/m1-window-pretooluse.py", ["--mode", "seat"]),
    ("heredoc-guard", ["--fail-closed", "--client", "--budget", "4"], "skills/golem-powers/heredoc-guard/hooks/heredoc-guard-pretooluse.py", []),
    ("secret-read-guard", ["--fail-closed", "--client", "--budget", "4"], "skills/golem-powers/secret-read-guard/hooks/secret-read-guard-pretooluse.py", []),
    ("merge-gate", ["--fail-closed", "--client", "--budget", "44"], "hooks/merge-gate.py", []),
]

# The launcher's own main() and finish(), unchanged; only _ask_helper is wrapped, to write
# one trace line ("helper", "died" or "miss <reason>") in the process that asked.
ASK = r'''
import importlib.util, sys
trace, launcher, argv = sys.argv[1], sys.argv[2], sys.argv[3:]
sys.argv = [launcher] + argv
spec = importlib.util.spec_from_file_location("golems_fail_open", launcher)
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)
ask = module._ask_helper
def traced(*args, **kwargs):
    answer = ask(*args, **kwargs)
    kind = "died" if answer is module.DIED else "miss %s" % module.MISS if answer is None else "helper"
    with open(trace, "a") as out:
        out.write(kind + "\n")
    return answer
module._ask_helper = traced
module.finish(module.main)
'''


class Parity:
    def __init__(self, tree, old_launcher=None):
        self.tree = os.path.realpath(tree)
        self.home = tempfile.mkdtemp(prefix="gp-")
        self.scratch = tempfile.mkdtemp(prefix="gq-")
        self.old = old_launcher or os.path.join(self.scratch, "fail-open-old.py")
        if old_launcher is None:
            with open(self.old, "wb") as handle:
                handle.write(subprocess.run(["git", "-C", self.tree, "show", "origin/master:scripts/hooks/fail-open.py"],
                                            env={"PATH": "/usr/bin:/bin"}, check=True, capture_output=True).stdout)
        self.ask_script = os.path.join(self.scratch, "ask.py")
        with open(self.ask_script, "w") as handle:
            handle.write(ASK)
        # The installed launcher is a copy outside the release folder; only such a copy asks.
        self.launcher = os.path.join(self.scratch, "golems-fail-open.py")
        shutil.copy(os.path.join(self.tree, "scripts", "hooks", "fail-open.py"), self.launcher)
        self.env = {"HOME": self.home, "PATH": "/opt/homebrew/bin:/usr/bin:/bin", "LANG": "en_US.UTF-8"}
        self.helper = None

    def _start(self):
        helper = os.path.join(self.tree, "scripts", "hooks", "guard-helper.py")
        self.helper = subprocess.Popen([sys.executable, "-I", "-B", helper, self.tree, "--idle", "600"], env=self.env,
                                       stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        probe = self.payload("true")
        deadline = time.monotonic() + 60
        while time.monotonic() < deadline:
            _, source = self._new(ROWS[4], probe)
            if source == "helper":
                return
            time.sleep(0.05)
        raise RuntimeError("helper never answered")

    def payload(self, command):
        return json.dumps({"session_id": "parity", "hook_event_name": "PreToolUse", "cwd": self.tree,
                           "tool_name": "Bash", "tool_input": {"command": command}})

    def _old(self, row, payload):
        _, flags, path, tail = row
        argv = [sys.executable, "-I", "-B", self.old, *flags, os.path.join(self.tree, path), *tail]
        return subprocess.run(argv, input=payload.encode(), capture_output=True, env=self.env, cwd=self.tree, timeout=120)

    def _new(self, row, payload):
        """The installed launcher's answer through main(), and where it came from."""
        _, flags, path, tail = row
        handle, trace = tempfile.mkstemp(prefix="gt-", dir=self.scratch)
        os.close(handle)
        try:
            argv = [sys.executable, "-I", "-B", self.ask_script, trace, self.launcher, *flags,
                    os.path.join(self.tree, path), *tail]
            done = subprocess.run(argv, input=payload.encode(), capture_output=True, env=self.env, cwd=self.tree,
                                  timeout=120)
            with open(trace) as handle:
                lines = handle.read().split("\n")
        finally:
            os.unlink(trace)
        return done, lines[0] if len(lines) == 2 else "trace:%r" % lines

    def run(self, cases, workers=4):
        if self.helper is None:
            self._start()
        report = {"cases": len(cases), "questions": 0, "helper_answers": 0, "fallbacks": 0, "died": 0,
                  "reasons": {}, "fallback_cases": [], "differ": []}

        def one(command):
            payload = self.payload(command)
            rows = []
            for row in ROWS:
                old, (new, source) = self._old(row, payload), self._new(row, payload)
                rows.append((row[0], old, new, source))
            return command, rows

        with ThreadPoolExecutor(workers) as pool:
            for command, rows in pool.map(one, cases):
                for name, old, new, source in rows:
                    report["questions"] += 1
                    if source == "helper":
                        report["helper_answers"] += 1
                    else:  # today's path answered (still compared below), or the guard died
                        report["died" if source == "died" else "fallbacks"] += 1
                        report["reasons"][source] = report["reasons"].get(source, 0) + 1
                        report["fallback_cases"].append({"guard": name, "reason": source, "command": command[:200]})
                    if (old.returncode, old.stdout, old.stderr) != (new.returncode, new.stdout, new.stderr):
                        report["differ"].append({"guard": name, "command": command[:200],
                                                 "old": [old.returncode, old.stdout[:300].decode("utf-8", "replace"),
                                                         old.stderr[:300].decode("utf-8", "replace")],
                                                 "new": [new.returncode, new.stdout[:300].decode("utf-8", "replace"),
                                                         new.stderr[:300].decode("utf-8", "replace")]})
        return report

    def close(self):
        if self.helper is not None:
            self.helper.terminate()
            self.helper.wait()
        shutil.rmtree(self.home, ignore_errors=True)
        shutil.rmtree(self.scratch, ignore_errors=True)


def main(argv):
    from guard_helper_cases import harvest
    old = argv[argv.index("--old-launcher") + 1] if "--old-launcher" in argv else None
    limit = int(argv[argv.index("--limit") + 1]) if "--limit" in argv else None
    workers = int(argv[argv.index("--workers") + 1]) if "--workers" in argv else 4
    out = argv[argv.index("--out") + 1] if "--out" in argv else None
    cases, files = harvest()
    cases = cases[:limit] if limit else cases
    if "--shard" in argv:  # --shard i/n: every n-th case from i, so shards run side by side
        index, count = map(int, argv[argv.index("--shard") + 1].split("/"))
        cases = cases[index::count]
    parity = Parity(os.path.dirname(os.path.dirname(HERE)), old)
    started = time.monotonic()
    try:
        report = parity.run(cases, workers)
    finally:
        parity.close()
    report["seconds"] = round(time.monotonic() - started)
    if out:
        with open(out, "w") as handle:
            json.dump(report, handle, indent=1)
    print(json.dumps({k: v for k, v in report.items() if k not in ("differ", "fallback_cases")}))
    print(f"cases from {files} test files; {len(report['differ'])} answers differ; {report['seconds']} s")
    for item in report["differ"][:20] + report["fallback_cases"][:20]:
        print(json.dumps(item))
    # A fallback is today's path answering, never a wrong answer; more than 1% means the
    # helper path was not really measured. A died guard is a failure here, and so is a run
    # (or a shard) with no question or no helper answer: it measured nothing.
    return 0 if (report["questions"] > 0 and report["helper_answers"] > 0 and not report["differ"]
                 and not report["died"] and report["fallbacks"] * 100 <= report["questions"]) else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
