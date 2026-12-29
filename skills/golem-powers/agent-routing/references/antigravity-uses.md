# Antigravity: the six uses in detail

> Read this before you dispatch a Gemini model on provider `antigravity`. Which uses exist, and who may run
> them: SKILL.md § Antigravity (Neon/Gemini). The rules every brief carries: [antigravity-hard-rules.md](antigravity-hard-rules.md).

## The uses

1. **The orchestrator shadow seats.** orc runs them; no other lead opens one.
2. **Narration script writing** in the audio-dashboard and narrationlayer lanes.
3. **Design help on the tokenlayer dashboard's UI.** Design help only: at most two Gemini children, owned by the tokenlayer lead. `claude.build` still builds with both design skills, and Codex reviews.
4. **Design review for the public websites sprint (Gemini 4 Neon only, `gemini.judgment`).** The lead of the public websites sprint dispatches it. Neon reviews the PR's visual design and taste and cites the PR's visual proof ([pr-loop Visual proof](../../pr-loop/SKILL.md#visual-proof)) for every finding. It is a review only: it writes nothing and builds nothing, and the lead checks each finding before acting on it. It runs beside the routed code reviewer, plus the red-team Claude where the UI flow requires one. It never counts as the required other-vendor review, and it never replaces the red-team Claude.
5. **A hold-only third voice on PRs that matter (Gemini 4 Neon only, `gemini.judgment`; owner ruling 21 Dec 2026).** On a PR that matters, such as performance work or public copy meant to sound human, any lead may ask Neon for a third opinion. Neon can only HOLD the PR: a concern it raises blocks the merge until the lead answers it. It never counts as a review and never replaces the other-vendor reviewer. It writes nothing; its opinion comes back only in its report. Any public copy Neon writes has its long dashes (em dashes) stripped before use.
6. **A throwaway proof of a speed-up (of the Gemini models, Neon alone, `gemini.judgment`; owner ruling, 23 Dec 2026).** Neon may build and test a small throwaway proof of a speed-up, not only propose one. Neon is not the only one who may: the normal builders in § Implementation and review may build a proof too. The proof shows that a gain is possible and about how big. Then `claude.build` or the Codex builder builds the real thing under the table in § Implementation and review, and a smaller gain than the proof showed is acceptable.

## Use 6: limits of the proof

- **Who and when:** the lead who owns the measured problem dispatches it, one proof at a time per lead. A baseline measurement exists first, and the proof is measured the same way.
- **Where it writes:** only inside its own worktree, on a branch that is never pushed and never opened as a PR. Nothing from it is merged or copied over as it is: the real build starts fresh and gets its normal other-vendor review.
- **What it never does:** no installs of any kind; no host, launch-agent or app changes; no `rm -r`. If the proof needs a package that is not there, it stops and says so.
- **Data and secrets:** invented data only. It never copies, exports or samples real records, from a live store, production, a local dump or a development database. It uses no secret from any source: not a file, not the environment, not a key store, not a CLI. A proof that needs real data or a secret stops and says so. A baseline taken on real data is measured again on the proof's invented data, so both numbers come from the same data; where another rule asks for the real data's baseline, invented data wins.
- **Cheaper helpers:** to save its own quota, it may hand parts of the building to cheaper models, `claude.subagent.cheap` or a small Codex model, through T3 children, never another Gemini. Each of those briefs carries the same hard rules, invented data and no secrets included, and those children work in the same worktree. This is the only case where `claude.subagent.cheap` writes code, and that code is throwaway.
- **Report and audit:** it reports the baseline, the proof's number, how it was measured, what was left out, and the diff as text. The lead audits the thread's activity afterwards, checks the number by rerunning the measurement once, then removes the worktree.
- **Weight:** it decides nothing, and a proof is never evidence that a change is safe.
- **The brief gate:** `antigravity-brief-gate` lets this use, and no other, name a build command. The brief needs four things, and the gate refuses a proof that misses one:
  1. The hard-rules file, named as `Read and follow <absolute path of references/antigravity-hard-rules.md>`.
  2. At its top, before any code block: `This is a throwaway proof of a speed-up (Antigravity use 6).`
  3. Beside it, the measured baseline with its number: `Baseline, measured today: 840 ms.`
  4. A Neon model in the dispatch.

  The gate also refuses a proof that names `git push`, `gh pr create` or `rm -r`. It still refuses an install, a dev server and a secrets file in every brief.

## What every brief carries

An Antigravity thread has no guard hooks, so the brief says what the child may write and carries the hard rules. A brief without them is not dispatched; the lead adds them first.

- **Every use:** worktree only; no `rm -r`; no secrets files and no `op`; no live store or prod data; no force push, remote branch delete or push to the default branch; no host, install or launch-agent changes.
- **A design review (use 4) or a hold (use 5)** carries them in read-only form: it may write nothing anywhere (no files, PR comments, reviews, commits, pushes or state-changing commands), and its findings come back only in its report.
- **A throwaway proof (use 6) carries them plus its own:** no push at all, no PR, no installs of any kind, no app changes, invented data only (no copy or export of real records), no secret from any source (file, environment, key store or CLI), and the same rules in every cheaper child's brief.

These rules are instructions, not enforcement: nothing in the thread prevents a breach, so the lead audits the thread's activity afterwards. That includes memory: an Antigravity thread can call BrainLayer (the hooks-off project setting only affects Claude seats), so its memory reads and writes are audited from its activity, never assumed off.
