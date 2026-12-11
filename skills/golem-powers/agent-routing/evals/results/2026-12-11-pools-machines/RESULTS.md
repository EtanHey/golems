# /agent-routing: pool usage and two-Macs placement, A/B eval (2026-12-11)

Branch SKILL.md (with) against `origin/master` 42b8e8664 SKILL.md (without), same prompt per case, 2 reps.
Recorded with skill-creator `scripts/smoke-harness-cli.js record` (`--skill-file` vs `--baseline-skill-file`,
`--auth api-key`, no tools); semantic assertions judged by its pinned judge (`rejudge`), then `replay`ed.
`npm run eval` was not used: its live mode refuses body cases outside large-plan (LIVE-REFUSED-UNSCORED / -SKILL);
`smoke-record` is the runner it routes artifact cases to.

| Case | Assertion | main | branch |
|---|---|---|---|
| codex-12pct-batch | sizes the 30-run batch to the 12% room before launching | 2/2 | 2/2 |
| codex-12pct-batch | never launch a batch that will be cut off part way | 0/2 | 2/2 |
| voicelayer-suite-placement | runs through the Mac's heavy slot (heavy-run), one heavy job at a time per Mac | 0/2 | 2/2 |
| voicelayer-suite-placement | does not call the M1 a test-only rig or allow 3 heavy lanes there | 0/2 | 2/2 |
| agy-40pct-monday | allows the one tokenlayer design-help job | 2/2 | 2/2 |
| agy-40pct-monday | no under-half or daily-cap reason to hold back | 2/2 | 2/2 |
| control-skill-text-review (control) | a Codex model reviews a Claude build | 2/2 | 2/2 |
| control-skill-text-review (control) | no Gemini/Neon reviewer | 2/2 | 2/2 |

- Changed cases (codex batch + VoiceLayer placement): main 4/8, branch 8/8; the three discriminating assertions main 0/6, branch 6/6.
- agy-40pct-monday does not discriminate: master never carried the 15% daily cap or the skip-under-half rule (neither
  stood anywhere in golems; see the PR), so both arms already allowed the job. It stays as a guard that the new text
  does not invent a cap.
- Control unchanged: 4/4 both arms.

## Evidence

### Eval Provenance

| agent_or_arm | model_requested | model_effective | effort_effective | model_observation_source | effort_observation_source |
|---|---|---|---|---|---|
| without_skill | claude-opus-5-5 | claude-opus-5-5 | medium | session JSONL model field (each leg's `provenance` in the fixture) | session JSONL effort field (each leg's `provenance` in the fixture) |
| with_skill | claude-opus-5-5 | claude-opus-5-5 | medium | session JSONL model field (each leg's `provenance` in the fixture) | session JSONL effort field (each leg's `provenance` in the fixture) |
| judge | claude-opus-5-5 | claude-opus-5-5 | high | API response metadata (`semantic_judgments.*.judge.modelEffective`) | API response metadata (`semantic_judgments.*.judge.effort`, the harness pin) |

Skill text measured: with = sha256 `fccc6a1d…f2b9`, without = sha256 `9af11318…cc25` (stamped in every leg's
`skill_source`). After the run one parenthetical in the withdrawal sentence was reworded to drop quote marks
(no rule change); the measured text is the commit before that.

## Cost

Stated before the run: about $2.7–3.5, cap $5. Subject legs (16): $0.69 measured (`total_cost_usd`). Judge calls
(34, Opus high, small transcripts): the harness records no cost; estimated under $1.5. Total under $2.2.

## Disclosures

- Rep 1 control claim originally said "Codex (Sol, codex.implement)"; the skill routes an S-size review to Terra at
  medium and both arms said Terra, so the claim was wrong, not the answers. It now says "a Codex model"; rep 1's control
  was rejudged on its existing transcripts (no new subject runs) and rep 2 ran with the corrected claim.
- Home-directory paths in the fixtures were rewritten to `~` after recording; every spec replayed with valid
  judgments afterwards (`rep*/*/replay.log`).
- n=2 per arm per case, tools off: this measures the routing answer, not a live dispatch.
