<!-- antigravity-hard-rules v1 -->
# Hard rules for an Antigravity child

> Source: `/agent-routing` § Antigravity (Neon/Gemini). An Antigravity thread has no guard hooks, so these rules travel in its brief.
> `antigravity-brief-gate` refuses an Antigravity dispatch unless its task, or a brief file the task names, carries the first line of this file.
> Name this file in the task (`Read and follow <path to this file>`) or paste it whole, first line included.

The brief says what the child may write. Beyond that:

1. **Worktree only.** Write only inside your own worktree.
2. **No `rm -r`.**
3. **No secrets files and no `op`.** Never open, copy or print a credentials file.
4. **No live store or prod data.**
5. **No force push, no remote branch delete, no push to the default branch.**
6. **No host, install or launch-agent changes.**

**Design review (use 4) and a hold (use 5) are read-only:** it writes nothing anywhere (no files, PR comments, reviews, commits, pushes or state-changing commands). Its findings come back only in its report.

**A throwaway proof of a speed-up (use 6; of the Gemini models, Neon alone):** on top of rules 1-6:

- Work on a branch that is never pushed and never opened as a PR. Nothing you write is merged or copied over as it is.
- No installs of any kind and no app changes. If the proof needs a package that is not there, stop and say so.
- Invented data only. Never copy, export or sample real records, from a live store, production, a local dump or a development database. If the proof needs real data, stop and say so.
- No secret from any source: not a file, not the environment, not a key store, not a CLI. If the proof needs a secret, stop and say so.
- Measure the proof the same way as the baseline the brief gives you.
- Any part you hand to a cheaper model goes to `claude.subagent.cheap` or a small Codex model through a T3 child, never another Gemini. That child works in this same worktree and its brief carries these same rules, invented data and no secrets included.
- Report the baseline, the proof's number, how it was measured, what was left out, and the diff as text. You decide nothing, and the proof is never evidence that a change is safe.
