---
name: pr-loop-lite
description: "Use when opening, updating, reviewing, or merging a pull request, responding to review comments, or checking PR readiness."
---

# Pull request loop

Follow the company's repository, review, evidence-sharing, and merge rules first. Confirm the intended base branch and what the user authorized before changing PR state.

## Pick the proof

Choose proof before opening the PR. For a behavior change, run the same check on the old and new behavior where feasible. Record the old failure and the new pass. When the baseline cannot be run, say so and explain how the check would catch the old behavior. Use each applicable row.

| Change | Evidence |
| --- | --- |
| Prompt or instructions | Compare old and new instructions on the same cases with written pass criteria, including false triggers and an unchanged control. Report model, counts, and limits. |
| UI layout, copy, or breakpoints | Capture before and after in the running UI at desktop and narrow widths, including the affected state or breakpoint boundary. |
| UI motion or timing | Capture before and after recordings and measure the behavior per frame or step. |
| Bug fix | Reproduce with real code and a representative fixture. Record failure on the base and success on the fix. |
| Race, retry, or rollback | Force the relevant event order with a deterministic test or check a model of the protocol. Prove the expected state after recovery. |
| Service, API, or CLI | Exercise the normal entry point through a real client and inspect the response or resulting state. |
| Hosted automation | Inspect a run on the hosting service. Record rollout proof as pending if it has to wait. |
| Comment, typo, or other edit with no behavior change | Run the relevant repository checks and state why behavior proof is unnecessary. |

## Open and review

1. Inspect the diff and check for unrelated edits or sensitive material. Run the focused checks. Open a **draft PR** by default, with a plain summary, steps to try it, and proof or gaps.
2. For a request to open or update a UI PR, include the Markdown image table below in the PR body or proposed body. Keep the table even when captures are pending or the PR cannot be opened from this session. Use company-approved storage and access. Pair the same view, data, width, and state in each row.

   | View and state | Before | After |
   | --- | --- | --- |
   | Desktop | Link or embed capture | Link or embed capture |
   | Narrow | Link or embed capture | Link or embed capture |

3. Verify each finding against the code and its required behavior. Label it **BLOCKING** for correctness, security, data loss, a broken contract, or missing required proof. Fix it, rerun proof, and record the resolution. Label optional polish and cleanup **NON-BLOCKING** and record any follow-up outside this PR. Treat a cosmetic typo in an internal name as NON-BLOCKING. For a correctness fix, add a check that fails before the fix. Only blockers justify a second round. Cap the loop at two rounds unless company policy requires more. Escalate unresolved blockers and leave the PR unmerged.
4. When a second reviewer is unavailable, walk the checklist below. Include the checklist in a handoff, even when independent approval blocks merge. Label the status **Self-review pending** until the checks are done. Record completed self-review separately from any independent approval.

## Self-review checklist

- [ ] Read the entire diff against the base and check the scope.
- [ ] Check the real entry point, affected callers, edge cases, and failure paths.
- [ ] Inspect the test output and open any linked before/after artifacts.
- [ ] Look for accidental secrets, private data, or unrelated files.
- [ ] Check that the PR body accurately describes the proof and any remaining gaps.

## Ready and merge

Mark ready per repository policy after the draft evidence and any required pre-ready review are in place. Check that the PR head SHA matches the commit being evaluated. Required checks must pass on that exact head and required approvals must still be valid for it. Recheck after any new push. Merge only when the PR is ready, blockers are resolved, all repository requirements pass, and merge is authorized. Report the PR link, head SHA, actual checks and reviews, and any remaining work. Never write that a review happened until you have seen it on the PR at the current head; otherwise say "requested, no review yet".
