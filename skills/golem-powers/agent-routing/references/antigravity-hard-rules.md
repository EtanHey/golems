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
