# New bot or ask frame

Fill this frame privately after reading [the skill](../SKILL.md) and its one
configured registry. `GROKBOT_REGISTRY_PATH` is required with no default; if
unset or the file is missing, stop and ask orc. Use it to describe a bot or one read-only ask, like an issue
template. It does not create a bot, authorize a routine, or send a request.

- Bot: <registry name, or proposed bot>
- Single job: <one read-only scouting or research job>
- Why this bot: <specialty that fits>
- Ask text: <one read-only ask; no credentials or secret contents>
- Expected output: <format and scope>
- Where it lands: <private output destination and orc thread/item>
- How we know it acted: <orchestrator bot answer in the thread matching this item>
- Entry route: <orchestrator bot from registry; lead posts to orc; orc writes the heading line addressed to it in the orc thread or inbox>

## Private registry fields to add or update

| Field | Content |
|---|---|
| `name` | Bot name; private data |
| `role` | Orchestrator or arm; identify exactly one relay orchestrator |
| `specialties` | What this bot is suited to scout or research |
| `reached_via` | Orchestrator and the orc thread or inbox route |
| `asks_we_send` | Read-only asks we route here; one ask per item |
| `output` | Expected format and private destination |
| `status` | Unverified, pending, answered, or unknown as evidence supports |
| `last_verified` | Date of the observed answer, or explicitly unverified |
| `notes` | Item/thread reference, send state, answer reference and limitations |

Route metadata belongs in `reached_via` and `notes`: the orchestrator bot, the
orc thread or inbox it polls, route verification state (proven once the registry
records the first answered relay) and that relay's thread/item and answer
reference. Keep these references private; never embed their values in public
files. Secret contents never enter transcripts or payloads. Missing route data
means stop and ask orc; this template is not an instruction to discover or test
an endpoint.

For an existing item, check its send state before proceeding; never repeat a send.
For an unprovisioned bot, hand the frame to orc and await the bot's own decision.
Use [ask](ask.md) only for an eligible single relay. Do not request a new routine
or scheduled run; never change, re-point or test the log-only webhook routine.
