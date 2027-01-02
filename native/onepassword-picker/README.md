# 1Password picker

An agent names the keys it needs. A window shows them all, the owner searches 1Password and picks an item
for each one, and the values are saved to one file under `~/.config`. The agent sees only the names.

```sh
swift build -c release --package-path native/onepassword-picker
native/onepassword-picker/.build/release/onepassword-picker --file ~/.config/<tool>/<name>.env ANTHROPIC_API_KEY OPENAI_API_KEY
```

It prints `saved:`, `cancelled:` and `failed:` lines with key names and exits 0 (all saved), 1 (some or
all cancelled) or 2 (failed). Add `--account <name>` if `op` is signed in to more than one account.

The keyboard is enough: type to search, Up and Down to move, Return to pick the highlighted item,
Command-Return to skip the remaining keys, Escape to clear the search, then step back, then cancel. If a
key already has a value, Left keeps the old one and Right replaces it. Return saves once nothing is open.

To save more than one field of an item, such as a login's username and password, ask for two names, for example
`ACME_USERNAME ACME_PASSWORD`. The owner picks the same item for both and chooses each field from the menu on its row.

A skipped key, and a key that keeps its old value, is not saved and is reported as `cancelled:`.

**Run it only with the owner there**, never from a loop, hook or schedule: 1Password asks for approval.

## Needs

- macOS 14 or later and the 1Password CLI (`op`) from Homebrew.
- 1Password > Settings > Developer > Integrate with 1Password CLI.
- On macOS 27, permission for the app that starts the picker: System Settings > Privacy & Security >
  Files & Folders > "Data shared by 1Password".

## What it protects

- The file is 0600 in a 0700 folder. It is written beside the target and renamed into place.
  A crash in that moment can leave a private `.<name>.env.<random>` copy, which is safe to delete.
- If another program changes the file during a save, nothing is written and the window says so. A change in the
  instant between that last look and the rename is still lost.
- A key that already has a value is replaced only after the owner chooses Replace. Neither answer is preset.
- The window names the program that asks and the folder it runs in. Programs choose their own name, so this
  is a hint and not proof.
- It refuses links, pipes, git repositories, Windows line endings, and files with a line that is not `NAME=value`.
  A bare dotfiles repository that uses the home folder as its work tree is not detected.
- `op` runs in the picker's own terminal session, so an approval does not cover other `op` calls by the agent.
- It does not hide the saved file: anything running as the owner can read it.

## Tests

`swift test --package-path native/onepassword-picker` uses a made-up `op` and a scratch home, and opens one
window for a moment. Debug builds read the `PICKER_TEST_*` variables; release builds do not contain them.
