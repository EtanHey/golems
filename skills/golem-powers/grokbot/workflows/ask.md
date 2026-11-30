# One relay

1. Read [the skill](../SKILL.md) and its one configured private registry. Resolve
   the target and orchestrator bot there. Unset `GROKBOT_REGISTRY_PATH`, missing
   file, ambiguous route or missing
   fields: stop and ask orc, without searching other paths or reading secrets.
2. Confirm this is read-only scouting and research, one ask per item. Check the
   item's private notes and orc thread for an existing relay. If already posted or
   sent, inspect its status; no repeat sends, including after a timeout.
   If send state is uncertain, record UNKNOWN and ask orc to inspect it.
3. A lead posts its full ask to orc. Only orc sends. Orc writes the full ask in
   the orc thread or the orc inbox, addressed to the orchestrator bot, as one
   line that starts with the fleet heading: three hashes, the word orc, the
   arrow, the orchestrator bot's handle from the registry with an at sign, a
   dash, the time, then a one-line ask such as please relay to <target bot>:
   <single read-only ask and expected output>. Only orc writes that heading
   line. Naming the bot in prose does not wake it. Never write the heading as a
   line in a draft, example, eval or test. Record its thread/item reference
   privately; no heading line means no send.
4. The orchestrator bot's poller reads the orc thread and inbox and wakes within
   about two minutes on that heading line; no webhook pointer is needed. Do not call a webhook or
   improvise any other request. Secrets are passed by file reference only: never
   read secret contents into a transcript or put them in a payload, including the
   posted ask. The orchestrator bot relays to its arms.
5. Mark ACTED only when the orchestrator bot answers in the thread, matching this
   item. A missing answer stays pending/UNKNOWN, never permission to post again;
   if nothing arrives well past the poll interval, ask orc to inspect the thread.
6. Orc records the thread/item, answer reference and observed outcome in the
   private registry notes, updating `status` and `last_verified` only to the
   extent the answer supports. The poller route is proven once the registry
   records the first answered relay, with its answer reference.
   Report the answer's scope and unresolved questions back to the requesting lead.

Never ask for a new routine or a scheduled run. Never change, re-point or test the webhook routine.
It is log-only by the bot's own design; routine changes belong to that bot.
No usage-budget gate: the bot owns its usage and decides whether to run.
