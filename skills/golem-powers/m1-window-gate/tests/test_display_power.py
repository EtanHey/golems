"""Synthetic stdin only. Never execute a fixture as a shell command."""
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
    "pmset", "pmset displaysleepnow", "pmset sleepnow", "pmset schedule cancelall",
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
    "pmset -g", "pmset -g batt", "sudo pmset -g assertions", "pmset -g custom",
    "ioreg -rn AppleSmartBattery", "caffeinate -d", "sleep 5", "docker restart app",
    "brew services restart app", "xcrun simctl shutdown all", "launchctl kickstart gui/1/app",
    "grep 'pmset displaysleepnow' file", "git commit -m 'fix reboot && shutdown'",
    "cat <<'EOF'\npmset sleepnow\nshutdown\nEOF", "echo 'CGSession -suspend && halt'",
    "ssh host 'echo reboot'", "open -a TextEdit", "osascript -e 'display dialog \"sleep or restart\"'",
    "osascript -e 'return \"pmset displaysleepnow\"'",
)


class DisplayPower(unittest.TestCase):
    def test_hook_events(self):
        scratch = ROOT / "docs.local/display-tests"
        scratch.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(dir=scratch) as home:
            for entry in ([ROOT / "scripts/hooks/fail-open.py", HOOK], [ADAPTER, "m1-window-gate"],
                          [ADAPTER, "m1-window-gate", "--mode", "seat"]):
                for command in REFUSE + ALLOW:
                    with self.subTest(entry=entry, command=command):
                        event = {"tool_name": "Bash", "tool_input": {"command": command},
                                 "hook_event_name": "PreToolUse", "cwd": home}
                        result = subprocess.run(
                            [sys.executable, "-I", "-B", *entry], cwd=home, text=True,
                            input=json.dumps(event), capture_output=True, timeout=10,
                            env={"HOME": home, "PATH": os.defpath, "CLAUDE_WORKER": "1"})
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
