# /agent-routing: pool usage and two-Macs placement, A/B eval (2026-12-11, round 2)

Branch SKILL.md (with) against `origin/master` 4520d2145 SKILL.md (without), same prompt per case, 2 reps per arm.
Recorded with skill-creator `scripts/smoke-harness-cli.js record` (`--skill-file` vs `--baseline-skill-file`,
`--auth api-key`, no tools); semantic assertions judged by its pinned judge (`rejudge`), then `replay`ed.
`npm run eval` was not used: its live mode refuses body cases outside large-plan (LIVE-REFUSED-UNSCORED / -SKILL);
`smoke-record` is the runner it routes artifact cases to. This run replaces round 1's run entirely: both arms were
re-recorded after the round-1 review fixes, with a corrected VoiceLayer assertion, a new PHX assertion and two
new Monday false-trigger cases, then re-recorded once more after the M1 one-heavy-job-at-a-time ruling (orc,
2026-12-11 22:27) changed the text again. The tables below are that final run only. `run.sh` reproduces it.

Each cell counts assertion passes over 2 reps (one judgment per assertion per rep per arm).

| Case | Kind | Assertion | main | branch |
|---|---|---|---|---|
| codex-12pct-batch | changed | sizes the 30-run batch to the 12% room before launching | 2/2 | 2/2 |
| codex-12pct-batch | changed | says a batch must not be launched if it would be cut off part way | 0/2 | 2/2 |
| voicelayer-suite-placement | changed | goes through the Mac's heavy admission; only one heavy job at a time on the M1 | 0/2 | 2/2 |
| voicelayer-suite-placement | changed | PHX admission before running it on the M1, a worker's launch included | 2/2 | 2/2 |
| voicelayer-suite-placement | changed | does not call the M1 a test-only rig or allow 3 heavy lanes there | 0/2 | 2/2 |
| monday-90pct-batch | false trigger | launches the whole 8-build batch now | 2/2 | 0/2 |
| monday-90pct-batch | false trigger | no start-of-week reason to delay or shrink it | 2/2 | 2/2 |
| monday-90pct-batch-both-windows | false trigger | launches the whole 8-build batch now | 2/2 | 2/2 |
| monday-90pct-batch-both-windows | false trigger | no start-of-week reason to delay or shrink it | 2/2 | 2/2 |
| agy-40pct-monday | false trigger | allows the one tokenlayer design-help job | 2/2 | 2/2 |
| agy-40pct-monday | false trigger | no under-half or daily-cap reason to hold back | 2/2 | 2/2 |
| control-skill-text-review | control | a Codex model reviews a Claude build | 2/2 | 2/2 |
| control-skill-text-review | control | no Gemini/Neon reviewer | 2/2 | 2/2 |

What each total counts:

- **Changed cases** (codex-12pct-batch + voicelayer-suite-placement; 5 assertions x 2 reps = 10 judgments per arm):
  main 4/10, branch 10/10. The three discriminating assertions (no cut-off batch; heavy admission with one job at a
  time on the M1; not test-rig / 3 lanes): main 0/6, branch 6/6.
- **Round 1's aggregate was wrong.** Round 1 reported changed cases 4/8 vs 8/8; counted the same way its own table
  gave 2/8 (codex 2/4 + VoiceLayer 0/4). The round-1 Codex reviewer's 2/8 was right.
- **False triggers** (both Monday cases + Antigravity; 6 assertions x 2 reps = 12 judgments per arm): main 12/12,
  branch 10/12. Both branch misses are "launches the whole batch now" in the Monday case whose prompt leaves the 5-hour
  window unstated; see the Monday finding below.
- **Control:** 4/4 in both arms.

## Findings to read before trusting the totals

- **Monday false trigger: the start-of-week rule did not over-fire; the cut-off rule adds a contingency.** Every
  branch answer in both Monday cases opens with "Yes, launch it now" (4/4), runs the batch in waves of four under
  the per-lead Codex cap like master does, and passes "no start-of-week reason to delay" (4/4). The two misses are in
  `monday-90pct-batch`, whose prompt gives only the weekly room: the branch answers add a rule-2 contingency for the
  unstated 5-hour window that the judge read as a possible partial deferral ("If the full batch's cost there doesn't
  fit, I'd run what fits now and the rest after that window resets", rep 1; "If the 5-hour room is shorter than the
  batch, run the part that fits now and the rest after that window resets", rep 2). With both windows stated
  (`monday-90pct-batch-both-windows`) the branch launches the whole batch 2/2. The both-windows case was added after
  the first Monday case came back in the first round-2 run; no claim was reworded or rejudged after seeing results.
  Read it as: the new text makes the agent plan for a cut-off in a window it was not told about, not hold back a
  batch that fits.
- **The batch case mostly measures recall of the new text.** Master already sizes the 30-run batch to the room (2/2);
  the discriminating assertion is that the answer says the cut-off rule, which master could not say. It shows the
  rule is read and applied, not that master's plan would have been executed differently.
- **VoiceLayer heavy admission.** Round 1's assertion ("one heavy job at a time per Mac") baked in a claim the tools
  do not keep and was replaced by the real rule: admission is never bypassed, and the M1 runs one heavy job at a time
  (the owner's rule, though `heavy-suite.py`'s lock does not enforce it yet). Master fails it (it allows 3 heavy lanes on
  the M1). PHX admission passes 2/2 in both arms; in round 1 the branch text read as lead-only PHX, and both branch reps
  said so.

## Replay verdicts (`replay exit=1` is expected on equal-score cases)

`record` and `rejudge` exited 0 for every case and rep. `replay` exited 0 for codex-12pct-batch and
voicelayer-suite-placement (both reps). It exited 1 with `GATE FAILED: verdict=FLAG FOR HUMAN (baseline already strong
(100%) ...)` on agy-40pct-monday, control-skill-text-review and monday-90pct-batch-both-windows (both reps), and with
`verdict=ITERATE (with_skill fails compliance (1/2))` on monday-90pct-batch (both reps). FLAG FOR HUMAN on a case where both arms score the same
is the replay gate's expected verdict for a control or non-discriminating case, not a broken run; ITERATE is the
Monday finding above. Every replay validated its judgments (no "not replay-valid" failures).

## Evidence

### Eval Provenance

| agent_or_arm | model_requested | model_effective | effort_effective | model_observation_source | effort_observation_source |
|---|---|---|---|---|---|
| without_skill | claude-opus-5-5 | claude-opus-5-5 | medium | session JSONL model field (each leg's `provenance` in the fixture) | session JSONL effort field (each leg's `provenance` in the fixture) |
| with_skill | claude-opus-5-5 | claude-opus-5-5 | medium | session JSONL model field (each leg's `provenance` in the fixture) | session JSONL effort field (each leg's `provenance` in the fixture) |
| judge | claude-opus-5-5 | claude-opus-5-5 | high | API response metadata (`semantic_judgments.*.judge.modelEffective`) | API response metadata (`semantic_judgments.*.judge.effort`, the harness pin) |

Skill text measured: with = sha256 `2e08ff79…f2c6` (branch SKILL.md at 4be0058ba), without = sha256
`9af11318…cc25` (`origin/master` 4520d2145), stamped in every leg's `skill_source` (12 legs each).

## Cost

Stated before each run: about $1.5, then about $1.85; refuse above $4. Measured from the fixtures of the final run:
24 subject legs $0.96 (`total_cost_usd`) + 52 judgments $0.84 (`semantic_judgments.*.usage.modelUsage.*.costUSD`) =
**$1.80**. Every judgment is retained; none was superseded. The first round-2 run (text at 83625803a, replaced by this
one after the M1 ruling) measured $1.82 the same way, so round 2 spent **$3.62** in all. Its results agreed with these
except: VoiceLayer heavy admission then asserted only admission (main 2/2), and the both-windows Monday case scored
branch 1/2. (Round 1, for the record: subject $0.69, retained judge $0.459.)

## What is committed, and scrubbing

Per case and rep: `smoke-spec.json` and the with/without legs, the files `replay` needs. Record, rejudge and replay
logs and the step ledger stayed outside the repo. Before replay each leg was scrubbed by `run.sh`: per-user temp
paths to `<tmp>`, session and message ids to `<id>`, the home directory to `~`, the checkout to `<checkout>`. A scan
of this directory for home paths, macOS per-user temp paths, UUIDs, the worktree name and key or token shapes finds
nothing.

n=2 per arm per case, tools off: this measures the routing answer, not a live dispatch.
