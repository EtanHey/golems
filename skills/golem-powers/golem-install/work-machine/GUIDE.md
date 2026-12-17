# Choose agent skills for your work machine

Follow this guide with the person setting up the machine. Start by explaining the local ground rules, then show the catalog with the technology each item assumes. Choose the skills together, then show each change before writing it. Discuss the optional installer only after the choices and adaptations are approved.

## Keep the setup local

- Keep company material and files made during setup on the work machine. Use only a company-approved agent and model for company material. Skip telemetry, uploads, memory services, and outside review bots.
- Ask before reading company repositories. Wait for a clear yes and a list of approved repositories. Use the interview alone if permission is missing.
- Use general workflow answers in chat. Keep secrets, internal identifiers, and company code out of the conversation. Use the company reader's local report for approved repository evidence.

## See what each skill assumes

Standing cost estimates the description loaded with the skill. On-use cost estimates the skill body or the hook's denial text. Both are approximate tokens from [the tier manifest](tiers.json). A dash means the reference has no installer token estimate. The manifest also lists external and fleet-only tools that stay outside the tier install.

| Skill or tool | What it does for you | Tech it assumes | Standing / on use | What to adapt |
| --- | --- | --- | ---: | --- |
| [eli5](https://github.com/EtanHey/golems/blob/master/skills/golem-powers/eli5/SKILL.md) | Explains a new topic in plain language. | Chat. For a visual walkthrough, rendered HTML with inline SVG or Mermaid. | 35 / 2,890 | Use the agent's local preview. Keep the walkthrough in chat if no preview is available. |
| [i-have-adhd](https://github.com/EtanHey/golems/blob/master/skills/golem-powers/i-have-adhd/SKILL.md) | Makes answers easy to act on and scan. | Chat and numbered lists. | 36 / 1,300 | Use the team's actual commands in action steps. |
| [unslop](https://github.com/EtanHey/golems/blob/master/skills/golem-powers/unslop/SKILL.md) | Edits prose while preserving evidence. | Text. The examples refer to a shell checker and internal guidance. | 63 / 3,176 | Keep the preservation rules and remove internal links and checker references that are unavailable. |
| [grill-me](https://github.com/EtanHey/golems/blob/master/skills/golem-powers/grill-me/SKILL.md) | Works through design decisions in rounds. | Repository and file reads when needed. Subagents for fact gathering. | 37 / 895 | Use sequential fact gathering on one seat. Keep the round format for design reviews. |
| [pr-loop-lite](editions/pr-loop-lite/SKILL.md) | Matches proof to a change and checks PR readiness. | A Git host with pull requests or merge requests and a review process. Uses CI or screenshots when the change calls for them. A second vendor is optional. | 31 / 1,112 | Use the company's host CLI and check names. Put evidence in approved storage. Use its human review and approval rules. |
| [never-fabricate-work](editions/never-fabricate-work/SKILL.md) | Verifies claims against files, test results, and real behavior. | Access to the artifacts and checks being cited. | 36 / 637 | Name the company's evidence locations and the checks for each client or service. |
| [large-plan-lite](editions/large-plan-lite/SKILL.md) | Plans multi-step work in one file with proof per step. | Markdown and the project's normal verification tools. | 29 / 498 | Use the team's plan and ticket conventions and its actual test commands. |
| [git-guardian hook](hooks/git-guardian.mjs) | Blocks common destructive Git and recursive deletion commands. | Node 20+, Git, and a Claude Code or Codex shell hook. | 0 / 22 (skipped on Cursor) | Check the app's tool names and the team's branch policy before enabling it. |
| [secret-read-guard hook](hooks/secret-read-guard.mjs) | Blocks common reads of credentials and environment dumps. | Node 20+ and a Claude Code or Codex tool hook. | 0 / 18 (skipped on Cursor) | Check the tool names and credential file patterns against local policy. |
| [heredoc-guard hook](hooks/heredoc-guard.mjs) | Blocks substitutions in unquoted shell heredocs. | Node 20+ and Bash-style heredocs. | 0 / 25 (skipped on Cursor) | Skip it on a PowerShell-only setup. Use a literal here-string when porting Bash examples. |
| [Company reader](company-reader/PROMPT.md) | Summarizes approved PR, review, and CI practices in a local report. | An approved agent and either local Git history or existing access via GitHub CLI (`gh`), GitLab CLI (`glab`), or Azure DevOps CLI. | — | Select the approved repositories and read path. Adapt the [report template](company-reader/REPORT-TEMPLATE.md) to the team's workflow. |
| [Windows programs](windows-programs.md) | Lists Windows apps and how to install them. | Windows, PowerShell, and WinGet for listed package commands. | — | Use the approved app catalog and skip programs already installed. |
| [Narrated page](narrated-page.md) (opt-in) | Builds a local page with spoken clips, visuals, and tap-to-answer cards, plus the checks it must pass. | A browser, an on-device speech engine, and small local scripts. | — | Use the machine's own voices. Keep the page and the listener's answers on the work machine. |

## Ask how the company works

Ask these in order. Ask exactly one question, then stop and wait for the answer. Skip questions the person has already answered.

1. Which Git host does the company use?
2. Which CI system runs the required checks?
   - If you need the check names for an adaptation, ask for them on a separate turn.
3. Whose approval is required to merge a change?
4. Which ticket system does the team use?
5. What languages does the team use?
   - If you need the test commands for an adaptation, ask for them on a separate turn.
6. Which shell is available on this machine?
7. Which AI subscription do you have at work?
   - Ask for the plan on a separate turn if it matters for the selection.
8. Which agent app will you use?
9. What does company policy allow the agent, its provider, and review tools to access?
10. If an optional extra needs WSL or Python, ask whether that prerequisite is allowed. Ask about each prerequisite separately if both matter. The kit itself needs neither.

If repository evidence would help, ask whether you may read company repositories. After a yes, ask which ones and follow the [company reader](company-reader/PROMPT.md). Keep its report local.

## Agree on a short list

Propose only the skills and hooks that fit the answers. For each one, show why it fits, the tech it assumes, the two token estimates, and the change it needs. Ask the person to add or remove items and approve the list.

For example, GitHub Actions, PowerShell, and one approved AI seat can use `pr-loop-lite` and `never-fabricate-work`. Name the required Actions checks, use PowerShell for examples, and follow the company's review policy. Use the self-review checklist when a second reviewer is unavailable.

A tier is a shortcut when every item in it fits. Choose individual items when the person wants a different list.

Find `<home>` with Node's `os.homedir()`. Save the general answers and approved choices to `<home>/agent-notes/work-machine-answers.json` after showing the proposed contents and getting a yes. Keep the file outside every repository and synced folder. Leave secrets and internal identifiers out of it.

## Copy and adapt the approved skills

Get the public golems sources. With Git, run `git clone https://github.com/EtanHey/golems.git`. Without Git, use **Code → Download ZIP** on the repository page and extract it locally.

1. Find the chosen app's user skills folder. For the built-in defaults, use `.claude/skills` for Claude Code, `.agents/skills` for Codex, or `.cursor/skills` for Cursor under the user's home directory. In T3 Code, use the folder for the underlying agent. Check custom locations for the chosen app.
2. Draft one copy per skill, including the supporting files it needs. Use copies instead of symlinks. Replace GitHub-only commands such as `gh` with the company's CLI where needed. Use PowerShell examples on native Windows and name the company's CI checks and ticket workflow. Remove steps that the company cannot use, such as a second AI reviewer on a one-seat setup.
3. Show the local diff for each skill, including new files and any changes to existing files. Ask for approval before writing. Keep the adapted copy in the user's skills folder, outside company repositories. If a destination already exists, agree on how to preserve it before changing it.
4. Verify that the app can find each copied skill. Try one with a synthetic example before using company material.

## Optionally use the installer for the final copy

Use the [local installer](install.mjs) only if all items a [tier](tiers.json) would install for the selected app match the approved, unmodified items. Use individual copies for a custom selection or adapted skills. Run `node --version` and confirm Node 20 or later. Run the installer from the public repo folder without network access.

Example for the small tier in Claude Code. The first command previews the targets, cost, and any hook settings additions.

```text
node skills/golem-powers/golem-install/work-machine/install.mjs --tier small --app claude
```

Confirm that every item is approved and show the file and settings changes. After approval, rerun with `--apply`.

```text
node skills/golem-powers/golem-install/work-machine/install.mjs --tier small --app claude --apply
```

Rerunning the same install is safe. Identical files and hook entries are reused. After previewing and approving a move from small to medium for Claude Code, upgrade with one command.

```text
node skills/golem-powers/golem-install/work-machine/install.mjs --tier medium --app claude --apply
```

Use `--app codex` for Codex or `--app cursor` for Cursor. Cursor copies the tier's skills and skips its hooks. The installer stops if an existing file has different contents. Keep adapted files in place and hand-copy the remaining approved items when there is a conflict. For a custom hook selection, copy the approved Node hook files and use the selected app's user hook settings to register them. Use the installer preview as a reference if it runs cleanly. Show the files, tool matchers, and settings diff for approval before enabling the hooks. In Codex, open `/hooks` in the CLI or **Settings → Hooks** in the app to trust the approved hooks.
