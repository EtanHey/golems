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
`output`, `status`, `last_verified`, `notes`. See [create](workflows/create.md) for
the frame and route metadata. Keep private values in that registry, never in
public skill files, evals, PRs or logs.

Secrets are passed by file reference only: never read secret contents into a
transcript or put them in a payload. The relay route needs no endpoint,
credentials or sending command, and this skill supplies none.

## Relay through orc

Every ask goes through the orchestrator bot named in the registry. Only orc sends.
A lead posts its request to orc; it never writes to the bot or calls a webhook itself.

1. Orc writes the full ask in the orc thread or the orc inbox, addressed to the
   orchestrator bot: “To <orchestrator bot>, please relay to <bot>: <full ask>.”
2. The orchestrator bot's poller reads the orc thread and inbox and wakes within
   about two minutes; no webhook pointer is needed.
3. The orchestrator bot relays to its arms and answers in the thread.

Mark ACTED only when the orchestrator bot answers in the thread. The posted ask,
silence, or an arm's unconfirmed output cannot upgrade it. Record pending or
unknown honestly; never infer completion. The poller route is proven once the
registry records the first answered relay.

## Limits on our asks

- Read-only scouting and research only; one ask per item; no repeat sends.
- Never ask for a new routine or a scheduled run.
- Never change, re-point or test the webhook routine. It is log-only by the bot's
  own design; routine changes are the bot's call.
- No usage-budget gate: the bot owns its usage and decides whether to run.

Follow [ask](workflows/ask.md) for a relay and [create](workflows/create.md) for a
new bot or ask frame. The create frame does not authorize provisioning a bot.
