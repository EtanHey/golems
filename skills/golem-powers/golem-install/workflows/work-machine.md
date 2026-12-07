# Set up the work machine

Get the [public golems repo](https://github.com/EtanHey/golems). Use `git clone https://github.com/EtanHey/golems.git` if Git is available. Otherwise, select **Code → Download ZIP** on GitHub and extract it. Run commands below from the repo folder. Check that `node --version` reports Node 20 or newer.

Ask these questions one at a time and wait for each answer. Save the answers and chosen tier and app to `<home>/agent-notes/work-machine-answers.json` as you go. Find the home directory with Node's `os.homedir()` and keep the file outside every repo.

1. **Which AI subscriptions did the company give you, and roughly which plans?** Ask about Claude, ChatGPT/Codex, Cursor, Copilot, Gemini, or none. Start with small for an unknown, limited, or free plan. Use medium for one paid plan with room, or large for two vendors or a large allowance.
2. **Which app will you use?** For T3 Code, ask which provider it will run. Use `claude` for Claude Code, `codex` for Codex, and `cursor` for Cursor if the dry run supports the chosen tier. For another app, keep the answers and skip the install.
3. **Is WSL allowed? Is Python allowed?** Record both. The kit and its hooks use Node on native Windows. WSL and Python only matter for optional extras.
4. **May I read the company's repos on this machine to learn how you work? Which repos?** Read only the repos explicitly approved, and only when you reach the company-reader step.
5. **Does the company allow AI review bots or outside AI services on its code?** If no or unsure, keep every `optIn` item off. A yes records company policy. Each such item still needs separate approval and stays outside the tier install.
6. **Install this?** First run the dry run below for the selected tier and app. Show the cost table and file and settings changes, then ask this question. Record the answer and apply only after an explicit yes.

```text
node skills/golem-powers/golem-install/work-machine/install.mjs --tier small --app claude
```

After confirmation, rerun the same command with `--apply`. Existing files with different contents need the user's decision before they can be replaced. Running the same install again is safe. To move from small to medium after a new preview and confirmation, run the same command with `--tier medium --apply` in place of `--tier small`.

In Codex, open `/hooks` in the CLI or **Settings → Hooks** in the app. Trust the new definitions there to enable them.

If present, follow [the local company reader](../work-machine/company-reader/PROMPT.md) after a yes to question 4. For optional programs on Windows, open [Windows programs](../work-machine/windows-programs.md) if present.
