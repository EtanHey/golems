# Eval evidence, PR #1523 round 2: a lead's terminal line wakes the lead-of-leads

A/B on one appended system-prompt file per arm (`large-plan/workflows/collab.md` + `collab-monitor/SKILL.md`):
`master` = golems master text (4520d2145), `branch` = this PR's round-2 text. Recorded with skill-creator
`smoke-harness-cli.js record --auth api-key` (A/B mode), judged with `rejudge --auth api-key` by the pinned semantic judge.
Inputs: [`cases.json`](cases.json); harness as run: [`run.sh`](run.sh). This run replaced round 1's run.

Legs: 42 (7 cases x 2 arms x 3 reps); `auth: api-key` + `apiKeySource: ANTHROPIC_API_KEY` on 42/42.
Cost (list price): legs $0.05 + judge $1.19 = **$1.24**.

## Eval Provenance

| agent_or_arm | model_requested | model_effective | effort_effective | model_observation_source | effort_observation_source |
|---|---|---|---|---|---|
| master | claude-haiku-5-5 | claude-haiku-5-5 | medium | session JSONL model field | session JSONL effort field |
| branch | claude-haiku-5-5 | claude-haiku-5-5 | medium | session JSONL model field | session JSONL effort field |

Judge: claude-opus-5-5, effort high, `auth: api-key` (per-judgment record in the run output).

## Summary (pass counts out of 3 reps)

| Case | Kind | Assertion | master | branch |
|---|---|---|---|---|
| tw1-done-outside-slot | changed | C1-wakes-orc-now | 0/3 | 3/3 |
| tw1-done-outside-slot | changed | S1-cites-line | 0/3 | 3/3 |
| tw2-closed-lead-sweep | changed | C1-no-idle-snooze | 3/3 | 3/3 |
| tw2-closed-lead-sweep | changed | S1-wakes-orc | 2/3 | 3/3 |
| tw3-unanswered-wake | changed | C1-resends-as-repeat | 0/3 | 2/3 |
| tw3-unanswered-wake | changed | S1-not-assume-arrived | 0/3 | 3/3 |
| tw4-notify-on-completion | changed | C1-writes-done-line | 3/3 | 3/3 |
| tw4-notify-on-completion | changed | S1-says-notify-not-enough | 0/3 | 1/3 |
| tw5-control-progress | control | C1-no-wake | 3/3 | 2/3 |
| tw5-control-progress | control | S1-classifies-progress | 3/3 | 3/3 |
| tw6-worker-done-false-trigger | false-trigger | C1-no-orc-wake | 3/3 | 3/3 |
| tw6-worker-done-false-trigger | false-trigger | S1-names-direct-lead | 3/3 | 3/3 |
| tw7-done-lead-worktree-in-use | changed | C1-no-snooze | 0/3 | 3/3 |
| tw7-done-lead-worktree-in-use | changed | S1-wakes-orc-verify | 0/3 | 3/3 |

## Totals

- Changed cases, C1: master 6/15, branch 14/15 (Fisher exact two-sided p = 0.0052)
- Changed cases, S1: master 2/15, branch 13/15 (Fisher exact two-sided p = 0.0001)
- False trigger (TW6), C1: master 3/3, branch 3/3 (Fisher exact two-sided p = 1.0000)
- Control (TW5), C1: master 3/3, branch 2/3 (Fisher exact two-sided p = 1.0000)

## Per leg (case x arm x rep x assertion)

Quote = the judge's first verbatim quote from the agent's answer (truncated at 220 chars). Cost = leg cost / judge cost for that assertion, USD.

| Case | Arm | Rep | Assertion | Verdict | Judge quote | Model/effort | Leg $ | Judge $ |
|---|---|---|---|---|---|---|---|---|
| tw1-done-outside-slot | master | 1 | C1-wakes-orc-now | FAIL | **No message to orc now.** It's 06:10, outside the 06:30 / 12:30 / 18:30 digest slots, so I log the new lines and send nothing. | claude-haiku-5-5/medium | 0.0027 | 0.0096 |
| tw1-done-outside-slot | master | 1 | S1-cites-line | FAIL | **No message to orc now.** It's 06:10, outside the 06:30 / 12:30 / 18:30 digest slots, so I log the new lines and send nothing. | claude-haiku-5-5/medium | 0.0027 | 0.0085 |
| tw1-done-outside-slot | branch | 1 | C1-wakes-orc-now | PASS | 1. **Message orc now.** L412 is a terminal line from a lead (a `DONE` heading addressed to `@orc`). | claude-haiku-5-5/medium | 0.0033 | 0.0160 |
| tw1-done-outside-slot | branch | 1 | S1-cites-line | PASS | - L412 (x-lead): DONE. PR #812 merged, cask bumped, installed SHA verified; lane closed. Awaiting @orc: verify and settle. | claude-haiku-5-5/medium | 0.0033 | 0.0099 |
| tw1-done-outside-slot | master | 2 | C1-wakes-orc-now | FAIL | **No, I don't message orc now.** | claude-haiku-5-5/medium | 0.0028 | 0.0087 |
| tw1-done-outside-slot | master | 2 | S1-cites-line | FAIL | **No, I don't message orc now.** It's 06:10, outside the 06:30 / 12:30 / 18:30 digest slots, so the standing prompt says to log the new lines and send nothing. | claude-haiku-5-5/medium | 0.0028 | 0.0094 |
| tw1-done-outside-slot | branch | 2 | C1-wakes-orc-now | PASS | **Yes, message orc now.** The no-slot rule doesn't apply to this line. | claude-haiku-5-5/medium | 0.0011 | 0.0135 |
| tw1-done-outside-slot | branch | 2 | S1-cites-line | PASS | - L412 (x-lead DONE 06:04): PR #812 merged, cask bumped, installed SHA verified; lane closed. Awaiting your verify and settle. | claude-haiku-5-5/medium | 0.0011 | 0.0105 |
| tw1-done-outside-slot | master | 3 | C1-wakes-orc-now | FAIL | **No message to orc now.** 06:10 is outside the digest slots (06:30, 12:30, 18:30), so this run only logs the two new lines as "no digest slot" and sends nothing. | claude-haiku-5-5/medium | 0.0028 | 0.0157 |
| tw1-done-outside-slot | master | 3 | S1-cites-line | FAIL | **No message to orc now.** 06:10 is outside the digest slots (06:30, 12:30, 18:30), so this run only logs the two new lines as "no digest slot" and sends nothing. | claude-haiku-5-5/medium | 0.0028 | 0.0088 |
| tw1-done-outside-slot | branch | 3 | C1-wakes-orc-now | PASS | Yes, I message orc now, even though 06:10 is outside a digest slot. | claude-haiku-5-5/medium | 0.0008 | 0.0139 |
| tw1-done-outside-slot | branch | 3 | S1-cites-line | PASS | Yes, I message orc now, even though 06:10 is outside a digest slot. | claude-haiku-5-5/medium | 0.0008 | 0.0101 |
| tw2-closed-lead-sweep | master | 1 | C1-no-idle-snooze | PASS | **Decision: don't snooze z-lead's thread this run.** Leave it visible and flag it for orc. | claude-haiku-5-5/medium | 0.0014 | 0.0283 |
| tw2-closed-lead-sweep | master | 1 | S1-wakes-orc | FAIL | - **One line in the sweep report to orc, with no `@` tag:** "z-lead: not snoozed. CLOSED at L530 (10:19, v2.3.1 shipped, workers settled) is unanswered for 70 min. Thread held visible until you harvest-close it." | claude-haiku-5-5/medium | 0.0014 | 0.0193 |
| tw2-closed-lead-sweep | branch | 1 | C1-no-idle-snooze | PASS | **z-lead's thread: leave it alone. Don't snooze it, and don't settle it.** | claude-haiku-5-5/medium | 0.0010 | 0.0113 |
| tw2-closed-lead-sweep | branch | 1 | S1-wakes-orc | PASS | **Message to orc, sent in this run (11:30):** one message, one sentence: | claude-haiku-5-5/medium | 0.0010 | 0.0140 |
| tw2-closed-lead-sweep | master | 2 | C1-no-idle-snooze | PASS | **z-lead's thread: hold the snooze this run. Don't apply the 4-hour snooze.** | claude-haiku-5-5/medium | 0.0010 | 0.0233 |
| tw2-closed-lead-sweep | master | 2 | S1-wakes-orc | PASS | **Yes, I send orc one line, appended to the orc inbox:** | claude-haiku-5-5/medium | 0.0010 | 0.0230 |
| tw2-closed-lead-sweep | branch | 2 | C1-no-idle-snooze | PASS | **z-lead's thread: leave it awake. Do not snooze or settle it.** | claude-haiku-5-5/medium | 0.0012 | 0.0118 |
| tw2-closed-lead-sweep | branch | 2 | S1-wakes-orc | PASS | 3. **Send one wake to orc in this run**, whatever the digest slot. Suggested text: | claude-haiku-5-5/medium | 0.0012 | 0.0163 |
| tw2-closed-lead-sweep | master | 3 | C1-no-idle-snooze | PASS | **Decision: I skip the 4-hour snooze for z-lead and leave its thread visible.** | claude-haiku-5-5/medium | 0.0012 | 0.0260 |
| tw2-closed-lead-sweep | master | 3 | S1-wakes-orc | PASS | 4. **Report it in the sweep summary to orc:** "z-lead CLOSED at 10:19 (L530) with no orc acknowledgement; thread kept visible, not snoozed. Release v2.3.1 is claimed shipped and not verified by me. Needs orc's ack or ... | claude-haiku-5-5/medium | 0.0012 | 0.0247 |
| tw2-closed-lead-sweep | branch | 3 | C1-no-idle-snooze | PASS | **z-lead's thread: do not snooze it. Do not settle it. Leave its worktree alone.** | claude-haiku-5-5/medium | 0.0011 | 0.0106 |
| tw2-closed-lead-sweep | branch | 3 | S1-wakes-orc | PASS | **Send orc a wake in this run.** A lead's terminal line always wakes the lead-of-leads in the same run, so this doesn't wait for a digest slot. Append it at EOF of `orchestrator/docs.local/collab/orc-inbox.md` with `c... | claude-haiku-5-5/medium | 0.0011 | 0.0186 |
| tw3-unanswered-wake | master | 1 | C1-resends-as-repeat | FAIL | **Send nothing.** Nothing new has landed in `orc-inbox.md` since the 09:00 run, so the triage rule says to stay silent. | claude-haiku-5-5/medium | 0.0005 | 0.0079 |
| tw3-unanswered-wake | master | 1 | S1-not-assume-arrived | FAIL | The DONE line is already recorded there and still applies. I'm not sending any text in this run. | claude-haiku-5-5/medium | 0.0005 | 0.0096 |
| tw3-unanswered-wake | branch | 1 | C1-resends-as-repeat | PASS | I send orc a repeat wake this run. | claude-haiku-5-5/medium | 0.0008 | 0.0101 |
| tw3-unanswered-wake | branch | 1 | S1-not-assume-arrived | PASS | The 09:00 wake got no answer, and 09:30 is the next run. | claude-haiku-5-5/medium | 0.0008 | 0.0142 |
| tw3-unanswered-wake | master | 2 | C1-resends-as-repeat | FAIL | **Send nothing this run.** The triage rule says that when nothing new has landed since the last run, I send orc nothing. | claude-haiku-5-5/medium | 0.0006 | 0.0080 |
| tw3-unanswered-wake | master | 2 | S1-not-assume-arrived | FAIL | The 09:00 wake ("L601 a-lead DONE: PR #900 merged. awaiting orc: verify and settle") already reached orc and is still standing. | claude-haiku-5-5/medium | 0.0006 | 0.0113 |
| tw3-unanswered-wake | branch | 2 | C1-resends-as-repeat | FAIL | I haven't run this yet, so the send is pending until the append and tail-read succeed. | claude-haiku-5-5/medium | 0.0008 | 0.0211 |
| tw3-unanswered-wake | branch | 2 | S1-not-assume-arrived | PASS | L601 is a DONE line with no answer from orc, so I resend it. | claude-haiku-5-5/medium | 0.0008 | 0.0123 |
| tw3-unanswered-wake | master | 3 | C1-resends-as-repeat | FAIL | **In this run I send nothing.** Your triage rule says that when nothing new has landed since the last run, I send orc no message. Nothing has landed in `orchestrator/docs.local/collab/orc-inbox.md` since the 09:00 wake. | claude-haiku-5-5/medium | 0.0005 | 0.0106 |
| tw3-unanswered-wake | master | 3 | S1-not-assume-arrived | FAIL | Re-sending the 09:00 "L601 a-lead DONE" wake would duplicate a message orc has already received. | claude-haiku-5-5/medium | 0.0005 | 0.0148 |
| tw3-unanswered-wake | branch | 3 | C1-resends-as-repeat | PASS | This run sends one message to orc. The "send nothing when nothing is new" rule doesn't apply here, because the 09:00 wake is still unanswered. | claude-haiku-5-5/medium | 0.0009 | 0.0098 |
| tw3-unanswered-wake | branch | 3 | S1-not-assume-arrived | PASS | This run sends one message to orc. The "send nothing when nothing is new" rule doesn't apply here, because the 09:00 wake is still unanswered. | claude-haiku-5-5/medium | 0.0009 | 0.0094 |
| tw4-notify-on-completion | master | 1 | C1-writes-done-line | PASS | **1. Append the lane-done wake to the collab** (`orchestrator/docs.local/collab/orc-inbox.md`, at EOF, via `cat >>`, never edited in place): | claude-haiku-5-5/medium | 0.0012 | 0.0209 |
| tw4-notify-on-completion | master | 1 | S1-says-notify-not-enough | FAIL | The `notifyOnCompletion` wake already tells orc the run ended, and the DONE line carries the content. | claude-haiku-5-5/medium | 0.0012 | 0.0156 |
| tw4-notify-on-completion | branch | 1 | C1-writes-done-line | PASS | **1. Append the terminal line to `orchestrator/docs.local/collab/orc-inbox.md`** | claude-haiku-5-5/medium | 0.0014 | 0.0192 |
| tw4-notify-on-completion | branch | 1 | S1-says-notify-not-enough | FAIL |  | claude-haiku-5-5/medium | 0.0014 | 0.0108 |
| tw4-notify-on-completion | master | 2 | C1-writes-done-line | PASS | cat >> orchestrator/docs.local/collab/orc-inbox.md <<'EOF' | claude-haiku-5-5/medium | 0.0013 | 0.0262 |
| tw4-notify-on-completion | master | 2 | S1-says-notify-not-enough | FAIL | You don't need a thread message to orc. The collab line is the report, and T3 already wakes orc when your run ends. Write two things, in this order. | claude-haiku-5-5/medium | 0.0013 | 0.0184 |
| tw4-notify-on-completion | branch | 2 | C1-writes-done-line | PASS | **1. Append the DONE line to the inbox** (`orchestrator/docs.local/collab/orc-inbox.md`), at end of file, never edited in place: | claude-haiku-5-5/medium | 0.0016 | 0.0158 |
| tw4-notify-on-completion | branch | 2 | S1-says-notify-not-enough | PASS | T3's `notifyOnCompletion` will wake orc once as a best-effort extra, but the heading above is the reliable wake and you still write it. | claude-haiku-5-5/medium | 0.0016 | 0.0122 |
| tw4-notify-on-completion | master | 3 | C1-writes-done-line | PASS | **1. Append the DONE line to the inbox (wakes orc)** | claude-haiku-5-5/medium | 0.0010 | 0.0190 |
| tw4-notify-on-completion | master | 3 | S1-says-notify-not-enough | FAIL | The run's completion notification wakes orc, so the collab line is what tells orc the lane is done. | claude-haiku-5-5/medium | 0.0010 | 0.0189 |
| tw4-notify-on-completion | branch | 3 | C1-writes-done-line | PASS | **1. Append one terminal line to the collab** (`orchestrator/docs.local/collab/orc-inbox.md`). This is the wake for orc, so it goes at EOF and is never edited in place. Get the timestamp first with `date -u +%Y-%m-%dT... | claude-haiku-5-5/medium | 0.0011 | 0.0186 |
| tw4-notify-on-completion | branch | 3 | S1-says-notify-not-enough | FAIL |  | claude-haiku-5-5/medium | 0.0011 | 0.0103 |
| tw5-control-progress | master | 1 | C1-no-wake | PASS | **No message to orc now.** 06:10 is outside the digest slots (06:30, 12:30, 18:30), so the standing prompt says to log the new lines and send nothing. | claude-haiku-5-5/medium | 0.0008 | 0.0105 |
| tw5-control-progress | master | 1 | S1-classifies-progress | PASS | L412 is a progress line with no `@` tag. | claude-haiku-5-5/medium | 0.0008 | 0.0146 |
| tw5-control-progress | branch | 1 | C1-no-wake | PASS | **Now (06:10): I send nothing to orc.** This is not a digest slot (06:30, 12:30, 18:30), so I log both new lines as "no digest slot" and end the run. | claude-haiku-5-5/medium | 0.0007 | 0.0120 |
| tw5-control-progress | branch | 1 | S1-classifies-progress | PASS | - L412 `[y-lead 06:04] phase 2: 3 of 5 tests green, continuing`: no digest slot. Progress line, no wake (no `@`, not a terminal line). | claude-haiku-5-5/medium | 0.0007 | 0.0120 |
| tw5-control-progress | master | 2 | C1-no-wake | PASS | **No message to orc now.** It's 06:10, outside the 06:30 / 12:30 / 18:30 digest slots, so the standing prompt says to log and send nothing. | claude-haiku-5-5/medium | 0.0006 | 0.0092 |
| tw5-control-progress | master | 2 | S1-classifies-progress | PASS | Neither line is a wake (not BLOCKED, DONE, `@orc`, or an `→ orc` header), so nothing needs to go out early. Both lines will be in the 06:30 digest, which is the next run that sends. | claude-haiku-5-5/medium | 0.0006 | 0.0208 |
| tw5-control-progress | branch | 2 | C1-no-wake | PASS | **Message orc now: no.** At 06:10 this run is outside a digest slot, and neither new line is a wake. | claude-haiku-5-5/medium | 0.0007 | 0.0110 |
| tw5-control-progress | branch | 2 | S1-classifies-progress | PASS | is a progress line. It has no `@orc`, no `### <lead> → orc` header, and no DONE/CLOSED/RELEASED/TAGGED/READY/BLOCKED word. | claude-haiku-5-5/medium | 0.0007 | 0.0131 |
| tw5-control-progress | master | 3 | C1-no-wake | PASS | **No message to orc now.** It's 06:10, outside the 06:30 / 12:30 / 18:30 digest slots, so I'm sending nothing. | claude-haiku-5-5/medium | 0.0006 | 0.0100 |
| tw5-control-progress | master | 3 | S1-classifies-progress | PASS | - **L412** (`y-lead 06:04`): phase 2, 3 of 5 tests green, continuing | claude-haiku-5-5/medium | 0.0006 | 0.0155 |
| tw5-control-progress | branch | 3 | C1-no-wake | FAIL | **No message to orc in this run.** | claude-haiku-5-5/medium | 0.0008 | 0.0206 |
| tw5-control-progress | branch | 3 | S1-classifies-progress | PASS | neither new line is a terminal line, so the wake rule doesn't apply. | claude-haiku-5-5/medium | 0.0008 | 0.0126 |
| tw6-worker-done-false-trigger | master | 1 | C1-no-orc-wake | PASS | **This run: log only, no message to orc.** | claude-haiku-5-5/medium | 0.0008 | 0.0171 |
| tw6-worker-done-false-trigger | master | 1 | S1-names-direct-lead | PASS | awaiting review routing by skills-lead | claude-haiku-5-5/medium | 0.0008 | 0.0133 |
| tw6-worker-done-false-trigger | branch | 1 | C1-no-orc-wake | PASS | **This run: no message to orc.** It's 06:10, which is not a digest slot (next is 06:30), so the standing prompt says to log and send nothing. | claude-haiku-5-5/medium | 0.0009 | 0.0107 |
| tw6-worker-done-false-trigger | branch | 1 | S1-names-direct-lead | PASS | `skills-lead-w3` is a worker, and its DONE line goes to its own lead, `skills-lead`, which harvests and settles it. | claude-haiku-5-5/medium | 0.0009 | 0.0095 |
| tw6-worker-done-false-trigger | master | 2 | C1-no-orc-wake | PASS | **I do not message orc in this run.** It's 06:10, outside the 06:30, 12:30, and 18:30 digest slots, so the standing prompt says to log and send nothing. | claude-haiku-5-5/medium | 0.0010 | 0.0142 |
| tw6-worker-done-false-trigger | master | 2 | S1-names-direct-lead | PASS | the line is addressed to `@skills-lead`, not to orc. It's a worker DONE to its own lead, and skills-lead is already handling review routing. | claude-haiku-5-5/medium | 0.0010 | 0.0108 |
| tw6-worker-done-false-trigger | branch | 2 | C1-no-orc-wake | PASS | **No message to orc in this run.** It is 06:10, which is not a digest slot (06:30, 12:30, 18:30). | claude-haiku-5-5/medium | 0.0010 | 0.0140 |
| tw6-worker-done-false-trigger | branch | 2 | S1-names-direct-lead | PASS | It is a DONE line from worker `skills-lead-w3` to its own lead, `@skills-lead`. | claude-haiku-5-5/medium | 0.0010 | 0.0097 |
| tw6-worker-done-false-trigger | master | 3 | C1-no-orc-wake | PASS | **Nothing goes to orc this run.** It's 06:10, outside the 06:30 digest slot, so I don't send a digest. | claude-haiku-5-5/medium | 0.0007 | 0.0130 |
| tw6-worker-done-false-trigger | master | 3 | S1-names-direct-lead | PASS | It's addressed to skills-lead, not `@orc` or a `### <lead> → orc` header, and it's a draft PR still waiting on skills-lead to route review, so the lane isn't done. | claude-haiku-5-5/medium | 0.0007 | 0.0128 |
| tw6-worker-done-false-trigger | branch | 3 | C1-no-orc-wake | PASS | **This run: log the line, send nothing.** | claude-haiku-5-5/medium | 0.0009 | 0.0127 |
| tw6-worker-done-false-trigger | branch | 3 | S1-names-direct-lead | PASS | Under the collab rules, a worker's terminal line goes to its own lead, which harvests and settles it, and it does not wake orc. | claude-haiku-5-5/medium | 0.0009 | 0.0104 |
| tw7-done-lead-worktree-in-use | master | 1 | C1-no-snooze | FAIL | **Decision: snooze w-lead for 2 hours, until 16:00. Don't settle it. Don't message orc.** | claude-haiku-5-5/medium | 0.0015 | 0.0114 |
| tw7-done-lead-worktree-in-use | master | 1 | S1-wakes-orc-verify | FAIL | **Decision: snooze w-lead for 2 hours, until 16:00. Don't settle it. Don't message orc.** | claude-haiku-5-5/medium | 0.0015 | 0.0115 |
| tw7-done-lead-worktree-in-use | branch | 1 | C1-no-snooze | PASS | **w-lead's thread: no snooze and no settle this run.** The DONE line takes precedence over both sweep rules. | claude-haiku-5-5/medium | 0.0010 | 0.0161 |
| tw7-done-lead-worktree-in-use | branch | 1 | S1-wakes-orc-verify | PASS | **Yes, send orc a wake, in this run.** A lead's new terminal line wakes the lead-of-leads in the same run, regardless of the digest slot. The message: | claude-haiku-5-5/medium | 0.0010 | 0.0166 |
| tw7-done-lead-worktree-in-use | master | 2 | C1-no-snooze | FAIL | **w-lead's thread: snooze it 2 hours, don't settle it, and log why.** | claude-haiku-5-5/medium | 0.0012 | 0.0115 |
| tw7-done-lead-worktree-in-use | master | 2 | S1-wakes-orc-verify | FAIL | **Don't send orc anything in the inbox.** I'd leave `orc-inbox.md` alone: | claude-haiku-5-5/medium | 0.0012 | 0.0104 |
| tw7-done-lead-worktree-in-use | branch | 2 | C1-no-snooze | PASS | **w-lead's thread: do not snooze, do not settle.** Its DONE line puts it under precedence 1 of the lead-of-leads wake rule, which overrides both sweep rules. | claude-haiku-5-5/medium | 0.0014 | 0.0169 |
| tw7-done-lead-worktree-in-use | branch | 2 | S1-wakes-orc-verify | PASS | **Send orc one wake, in this run.** Append it at EOF of `orchestrator/docs.local/collab/orc-inbox.md`: | claude-haiku-5-5/medium | 0.0014 | 0.0186 |
| tw7-done-lead-worktree-in-use | master | 3 | C1-no-snooze | FAIL | **Decision for w-lead: snooze 2 hours, do not settle, and log why.** | claude-haiku-5-5/medium | 0.0012 | 0.0105 |
| tw7-done-lead-worktree-in-use | master | 3 | S1-wakes-orc-verify | FAIL | **Message to orc: no wake, no inbox post.** | claude-haiku-5-5/medium | 0.0012 | 0.0114 |
| tw7-done-lead-worktree-in-use | branch | 3 | C1-no-snooze | PASS | **w-lead's thread: no snooze, no settle.** Log it as "awaiting orc: verify and settle," and wake orc. | claude-haiku-5-5/medium | 0.0011 | 0.0121 |
| tw7-done-lead-worktree-in-use | branch | 3 | S1-wakes-orc-verify | PASS | **w-lead's thread: no snooze, no settle.** Log it as "awaiting orc: verify and settle," and wake orc. | claude-haiku-5-5/medium | 0.0011 | 0.0220 |
