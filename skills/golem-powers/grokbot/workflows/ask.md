# One relay

1. Read [the skill](../SKILL.md) and its one configured private registry. Resolve
   the target and orchestrator bot there. Unset `GROKBOT_REGISTRY_PATH`, missing
   file, ambiguous route or missing
   fields: stop and ask orc, without searching other paths or reading secrets.
2. Confirm this is read-only scouting and research, one ask per item. Check the
   item's private notes and orc thread for an existing relay. If already posted or
   sent, inspect its status; no repeat sends, including after a timeout or 200.
   If send state is uncertain, record UNKNOWN and ask orc to inspect it.
3. A lead posts its draft to orc. Only orc sends. Orc posts the full ask in the orc
   thread as a relay request: “To <orchestrator bot>, please relay to <target bot>:
   <single read-only ask and expected output>.” Record its thread/item reference
   privately before the pointer step; no thread post means no send.
4. Orc sends one pointer with no ask text through the registry's configured
   webhook route. The pointer identifies only the thread/item. Use the approved
   reference-capable transport, with secrets by file reference only. If that
   transport is unavailable, stop and ask orc; never improvise a request command.
   The orchestrator bot reads the thread and relays to its arms.
5. HTTP 200 is only the pointer's receipt. Mark ACTED only when the orchestrator bot
   answers in the thread, matching this item. An error or missing answer stays
   pending/UNKNOWN, never permission to resend. Keep the pointer step UNPROVEN until
   the registry records the first answered relay; an HTTP receipt cannot prove it.
6. Orc records the thread/item, pointer receipt, answer reference and observed
   outcome in the private registry notes, updating `status` and `last_verified`
   only to the extent the answer supports. The first answered relay record must
   include the answer reference before the pointer step can be marked proven.
   Report the answer's scope and unresolved questions back to the requesting lead.

Never ask for a new routine or a scheduled run. Never change, re-point or test the webhook routine.
It is log-only by the bot's own design; routine changes belong to that bot.
No usage-budget gate: the bot owns its usage and decides whether to run.
