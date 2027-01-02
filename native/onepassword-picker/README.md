# 1Password picker

An agent names the keys it needs. A window opens, the owner picks a 1Password item for each one from a
searchable list, and the values are saved to one file under `~/.config`. The agent sees only the names.

```sh
swift build -c release --package-path native/onepassword-picker
native/onepassword-picker/.build/release/onepassword-picker --file ~/.config/<tool>/<name>.env ANTHROPIC_API_KEY OPENAI_API_KEY
```

It prints `saved:`, `cancelled:` and `failed:` lines with key names and exits 0 (all saved), 1 (some or
all cancelled) or 2 (failed). Add `--account <name>` if `op` is signed in to more than one account.

**Every run asks for a fingerprint.** Run it only with the owner there, never from a loop, hook or schedule.

## Needs

- macOS 14 or later and the 1Password CLI (`op`) from Homebrew.
- 1Password > Settings > Developer > Integrate with 1Password CLI.
- On macOS 27, permission for the app that starts the picker: System Settings > Privacy & Security >
  Files & Folders > "Data shared by 1Password".

## What it protects

- The file is 0600 in a 0700 folder. It is written beside the target and renamed into place.
  A crash in that moment can leave a private `.<name>.env.<random>` copy, which is safe to delete.
- A key that already has a value is replaced only after a yes in the window.
- It refuses links, pipes, git repositories, Windows line endings, and files with a line that is not `NAME=value`.
  A bare dotfiles repository that uses the home folder as its work tree is not detected.
- `op` runs in the picker's own terminal session, so an approval does not cover other `op` calls by the agent.
- It does not hide the saved file: anything running as the owner can read it.

## Tests

`swift test --package-path native/onepassword-picker` uses a made-up `op` and a scratch home, and opens one
window for a moment. Debug builds read the `PICKER_TEST_*` variables; release builds do not contain them.
