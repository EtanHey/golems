# One ask

1. Read [the skill](../SKILL.md) and its one configured private registry. Resolve
   the target and orchestrator bot there. Unset `GROKBOT_REGISTRY_PATH`, missing
   file, ambiguous route or missing
   fields: stop and ask orc, without searching other paths or reading secrets.
2. Confirm this is read-only scouting and research, one ask per item. Check the
   item's private notes and orc thread for an existing ask. If already posted or
   sent, inspect its status; no repeat sends, including after a timeout.
   If send state is uncertain, record UNKNOWN and ask orc to inspect it.
3. A lead posts its full ask to orc and leaves all bot addressing to orc. Only
   orc sends. Orc writes the full ask and expected output in the orc thread or
   the orc inbox. For an arm whose `reached_via` indicates a direct route, orc
   addresses the heading to that arm using the arm's handle from the registry.
   For any other bot, orc addresses the heading to the orchestrator bot and
   names the intended recipient in the ask. The orchestrator bot relays the ask.
   The ask starts with the fleet heading, written as three hashes, the word orc,
   the arrow, the destination's handle from the registry with an at sign, a
   dash, the time, then a one-line ask. Only orc writes the heading line.
   Naming the bot in prose does not wake it. Never write the heading as a line
   in a draft, example, eval or test. Record its thread/item reference privately.
4. Orc's gang-link workflow delivers a pointer when the heading names a
   destination. The orchestrator bot receives a log copy of every ask, including
   direct asks. A destination with missing route files is skipped without
   failing. Its pointer is delivered later. Leads and this skill never call a
   webhook. Secrets are passed by file reference only. Never read secret
   contents into a transcript or put them in a payload, including the posted ask.
5. HTTP 200 confirms receipt only. Mark ACTED only when the addressed bot answers
   in the orc inbox or thread and the answer matches the item. Use the arm's
   answer for a direct ask and the orchestrator bot's answer for a relay. A missing
   answer stays pending or UNKNOWN. Ask orc to inspect the existing item if needed.
6. Orc records the thread/item, answer reference and observed outcome in the
   private registry notes, updating `status` and `last_verified` only to the
   extent the answer supports. Record the first matching answer with its
   reference to verify the route.
   Report the answer's scope and unresolved questions back to the requesting lead.

Never ask for a new routine or a scheduled run. Never change, re-point or test the webhook routine.
It is log-only by the bot's own design; routine changes belong to that bot.
No usage-budget gate: the bot owns its usage and decides whether to run.
