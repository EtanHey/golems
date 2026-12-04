---
name: grokbot
description: "Grok bot scouting/relay, ask the X collector, use /grokbot. NOT GitHub issues."
requires:
  - GROKBOT_REGISTRY_PATH
---

# Grok Bot

Grok Bot is xAI's agent app. Bots run in xAI's cloud; we cannot see their model
or run history. This skill encodes our relay preferences, not access to that app.
Use it for read-only scouting and research asks. GitHub issues use the normal
GitHub workflow instead.

## Read the private registry first

`GROKBOT_REGISTRY_PATH` is required, with no default. If it is unset or empty,
stop and ask orc. Orc keeps the private registry on its own machine and sets the
variable there. Do not guess a location or search for copies.

Read only this one resolved path, from `GROKBOT_REGISTRY_PATH`. If the file is
missing or unreadable, stop and ask orc. Missing or ambiguous orchestrator/route
fields also mean stop and ask orc.

The registry holds the orchestrator bot, its arms, route references and verification
state. Per-bot fields: `name`, `role`, `specialties`, `reached_via`, `asks_we_send`,
`output`, `status`, `last_verified`, `notes`. `reached_via` records whether a bot
uses a direct route or a relay through the orchestrator bot. See
[create](workflows/create.md) for the frame and route metadata. Keep private
values in that registry, never in public skill files, evals, PRs or logs. Never
write the wake heading as a line in any public file, example, eval or test.
Copying that line into the inbox would wake the bot.

Secrets are passed by file reference only: never read secret contents into a
transcript or put them in a payload. This skill supplies no endpoint, credentials
or sending command.

## Relay through orc

Only orc sends. A lead posts its full ask to orc and leaves all bot addressing
to orc.

1. Orc writes the full ask in the orc thread or the orc inbox. For an arm whose
   `reached_via` indicates a direct route, orc addresses the heading to that arm
   using the arm's handle from the registry. Three arms currently use this route,
   including the site auditor and the X collector. For any other bot, orc addresses
   the heading to the orchestrator bot and names the intended recipient in the ask.
   The orchestrator bot relays the ask.
2. The ask starts with the fleet heading, written as three hashes, the word orc,
   the arrow, the destination's handle from the registry with an at sign, a
   dash, the time, then a one-line ask. Only orc writes the heading line.
   Naming the bot in prose does not wake it.
3. Orc's gang-link workflow delivers a pointer when the heading names a
   destination. The orchestrator bot receives a log copy of every ask,
   including direct asks. A destination with missing route files is skipped
   without failing. Its pointer is delivered later. Leads and this skill never
   call a webhook.

HTTP 200 confirms receipt only. Mark ACTED only when the addressed bot answers
in the orc inbox or thread and the answer matches the item. For a direct ask,
only the arm's answer counts. For a relay, use the orchestrator bot's answer.
Keep the item pending or UNKNOWN until there is a matching answer.

## Limits on our asks

- Read-only scouting and research only; one ask per item; no repeat sends.
- Never ask for a new routine or a scheduled run.
- Never change, re-point or test the webhook routine. It is log-only by the bot's
  own design; routine changes are the bot's call.
- No usage-budget gate: the bot owns its usage and decides whether to run.

Follow [ask](workflows/ask.md) for a single ask and [create](workflows/create.md) for a
new bot or ask frame. The create frame does not authorize provisioning a bot.
