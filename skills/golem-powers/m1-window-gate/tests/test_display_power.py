"""Synthetic stdin only. Never execute a fixture as a shell command."""
from concurrent.futures import ThreadPoolExecutor
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[4]
HOOK = ROOT / "skills/golem-powers/m1-window-gate/hooks/m1-window-pretooluse.py"
ADAPTER = ROOT / "scripts/hooks/codex-policy-hook.py"
REFUSE = (
    "/System/Library/CoreServices/ScreenSaverEngine.app/Contents/MacOS/ScreenSaverEngine",
    "sysadminctl -screenLock immediate -password dummy", "sysadminctl -screenLock off",
    "sysadminctl -screenLock 30", "launchctl reboot userspace", "launchctl reboot",
    "timeout 5 pmset sleepnow", "gtimeout -k 1 5 reboot", "arch -arm64 halt",
    """osascript <<< 'tell application "Finder" to restart'""",
    """osascript <<'EOF'\ntell application "System Events" to sleep\nEOF""",
    """printf '%s\\n' 'tell application "Finder" to restart' | osascript""",
    """echo 'tell application "Finder" to shut down' | osascript""",
    """osascript -l JavaScript -e 'Application("System Events").sleep()'""",
    """osascript -l JavaScript -e 'Application("Finder").restart()'""",
    """osascript -l JavaScript -e "Application('Finder').shutDown()" """,
    "bash <<'EOF'\nreboot\nEOF", "sh -s <<'EOF'\nhalt\nEOF",
    "ssh host 'bash -s' <<'EOF'\npmset sleepnow\nEOF",
    "eval 'pmset sleepnow'", "mosh host -- reboot", r"$'pm\x73et' sleepnow",
    """osascript -e 'tell application "System Events" to keystroke "q" using command down & control down'""",
    """osascript -e 'tell process "System Events" to click menu item "Restart…" of menu "Apple"'""",
    "command pmset sleepnow", "pmset displaysleepnow", "pmset sleepnow", "pmset schedule cancelall",
    "pmset repeat cancel", "pmset restoredefaults", "pmset -a displaysleep 1",
    "sudo /usr/bin/pmset -b sleep 5", "env X=y nohup pmset sleepnow",
    "true && sudo -n shutdown -h now", "/sbin/halt", "reboot",
    "ssh host 'pmset displaysleepnow'", "ssh -p 22 host 'true && sudo reboot'",
    "bash -c 'halt'", "echo $(pmset sleepnow)", "nohup shutdown -r now",
    "CGSession -suspend", "open -a ScreenSaverEngine",
    "open /System/Library/CoreServices/ScreenSaverEngine.app",
    "open -b com.apple.ScreenSaver.Engine",
    """osascript -e 'tell application "System Events" to sleep'""",
    """osascript -e 'tell application "Finder" to restart'""",
    """osascript -e 'tell application "System Events" to shut down'""",
    """osascript -e 'tell application "System Events" to start current screen saver'""",
    """osascript -e 'tell application "ScreenSaverEngine" to activate'""",
    """osascript -e 'tell application "System Events" to keystroke "q" using {control down, command down}'""",
    """osascript -e 'do shell script "pmset displaysleepnow"'""",
    """osascript -e 'tell application "System Events" to click menu item "Lock Screen" of menu 1'""",
    """osascript -e 'tell application "System Events"' -e 'sleep' -e 'end tell'""",
    """osascript -e 'tell application "System Events" to sleep displays'""",
    """osascript -e 'tell application "System Events" to key code 12 using {command down, control down}'""",
    """osascript -e 'tell application "System Events" to start screen saver "Flurry"'""",
)
ALLOW = (
    "sysadminctl -screenLock status", "launchctl print system", "launchctl kickstart reboot",
    "git commit -F - <<'EOF'\nreboot\nEOF", "python3 - <<'EOF'\nhalt\nEOF",
    "open https://example.com/screensaver", "open ~/Pictures/screensaver", "open screensaver",
    "open ~/Desktop/ScreenSaver.md", "pmset", "pmset --help", "pmset -h", "man pmset",
    *(f"{query} {name}" for query in ("command -v", "command -V", "type", "which", "sudo -l")
      for name in ("pmset", "shutdown", "reboot", "halt")),
    "command -v pmset >/dev/null && pmset -g batt", "if command -v reboot >/dev/null; then echo y; fi",
    '[ -x "$(command -v pmset)" ] && echo ok', "sudo -l /sbin/shutdown", "sudo -ll reboot",
    "sudo -U user -l reboot", "./scripts/reboot --dry-run", "tools/shutdown",
    """osascript -e 'tell process "Docker Desktop" to click menu item "Restart" of menu 1'""",
    """osascript -e 'tell process "Music" to click menu item "Sleep Timer" of menu 1'""",
    "osascript -e 'delay 2'", "echo 'reboot' | cat", "echo 'restart' | osascript -e 'delay 2'",
    "pmset -g", "pmset -g batt", "sudo pmset -g assertions", "pmset -g custom",
    "ioreg -rn AppleSmartBattery", "caffeinate -d", "sleep 5", "docker restart app",
    "brew services restart app", "xcrun simctl shutdown all", "launchctl kickstart gui/1/app",
    "grep 'pmset displaysleepnow' file", "git commit -m 'fix reboot && shutdown'",
    "cat <<'EOF'\npmset sleepnow\nshutdown\nEOF", "echo 'CGSession -suspend && halt'",
    "ssh host 'echo reboot'", "open -a TextEdit", "osascript -e 'display dialog \"sleep or restart\"'",
    "osascript -e 'return \"pmset displaysleepnow\"'",
)


class DisplayPower(unittest.TestCase):
    def test_literal_dialog_sentence(self):
        import runpy

        action = runpy.run_path(str(HOOK))["power_action"]
        dialog = 'display dialog "Read then sleep well"'
        self.assertFalse(action('osascript', ['-e', dialog], 0, ''))
        self.assertTrue(action('osascript', ['-e', dialog, '-e', 'if true then sleep'], 0, ''))
        self.assertTrue(action('osascript', ['-e', 'if true then sleep'], 0, ''))

    def test_returned_sentence(self):
        import runpy

        matches = runpy.run_path(str(HOOK))["bash_matches"]
        self.assertFalse(matches("""osascript -e 'return "Read then sleep well"'"""))
        self.assertTrue(matches("""osascript -e 'if true then sleep'"""))
        self.assertTrue(matches("""osascript -e 'if true then sleep' -e 'return "done"'"""))

    def test_hook_events(self):
        scratch = ROOT / "docs.local/display-tests"
        scratch.mkdir(parents=True, exist_ok=True)
        entries = ([ROOT / "scripts/hooks/fail-open.py", HOOK], [ADAPTER, "m1-window-gate"],
                   [ADAPTER, "m1-window-gate", "--mode", "seat"])

        def run_event(entry, command):
            with tempfile.TemporaryDirectory(dir=scratch) as home:
                event = {"tool_name": "Bash", "tool_input": {"command": command},
                         "hook_event_name": "PreToolUse", "cwd": home}
                return subprocess.run(
                    [sys.executable, "-I", "-B", *entry], cwd=home, text=True,
                    input=json.dumps(event), capture_output=True, timeout=10,
                    env={"HOME": home, "PATH": os.defpath, "CLAUDE_WORKER": "1"})

        with ThreadPoolExecutor(max_workers=4) as pool:
            cases = [(entry, command, pool.submit(run_event, entry, command))
                     for entry in entries for command in REFUSE + ALLOW]
            for entry, command, future in cases:
                with self.subTest(entry=entry, command=command):
                    result = future.result()
                    blocked = command in REFUSE
                    self.assertEqual(result.returncode, 2 if blocked and HOOK in entry else 0, result.stderr)
                    decision = json.loads(result.stdout).get("hookSpecificOutput", {})
                    if blocked:
                        self.assertEqual(decision.get("permissionDecision"), "deny")
                        self.assertIn("pmset -g", decision["permissionDecisionReason"])
                    else:
                        self.assertFalse(decision)


if __name__ == "__main__":
    unittest.main()
