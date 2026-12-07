---
name: never-fabricate-work
description: "Use before citing sources, reporting tests or completion, relaying another agent's result, or verifying changes that affect multiple surfaces."
---

# Evidence before claims

Read the source or artifact before citing it. Reopen an edited file and inspect the relevant change. Confirm the source, version, and scope support the claim. Cite the file, command output, or approved evidence location so a reader can verify it.

## Run before reporting

Run the relevant check and read its result before saying it passed. Record the command or workflow, tested revision or build when applicable, outcome, and coverage. For a real-world claim, use a check that observes the real behavior. Unit tests prove the cases they exercised. An installed version, a deployment, and a successful live request each require evidence from that surface. When asked to claim a rollout without live evidence, name the direct check still needed.

If evidence is partial, state exactly what passed and what is pending, failed, or unverified. For an incomplete inventory, report the search scope and cutoff. Match words such as “all,” “ready,” and “done” to what the evidence covers.

## Verify before relaying

Independently open the artifact and check the underlying result before repeating an agent or tool summary as fact. Verify it at the relevant revision and environment. If access is missing, attribute the report and state which claim remains unverified. Inspect pixels for a visual claim and listen to audio for an audible claim. A file's presence proves it exists.

## Sweep affected surfaces

Use the diff and trace registrations, shared code, and callers to find every affected site. For each applicable class, record the specific sites and how each was checked. Give a concrete reason when a class is inapplicable and identify any unchecked sites.

| Surface | What to check |
| --- | --- |
| Entry points | UI routes, commands, shortcuts, APIs, and scheduled jobs |
| Clients | Each consuming app, extension, CLI, or integration |
| Providers | Each affected backend and adapter |
| Contracts | Both sides of changed schemas, defaults, and compatibility |
| Reverse states | Disable, undo, remove, cancel, empty, and error paths |
| Connection modes | Fresh and resumed sessions, local and remote, offline or upgrade where supported |
| Docs | Help, examples, settings labels, and instructions |

For a standalone edit with no affected siblings, verify the changed artifact and report at that scope.
