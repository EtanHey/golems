---
name: large-plan-lite
description: "Use when asked to plan a feature, migration, or other multi-step change with dependencies, risks, and verification."
---

# Plan a multi-step change

Read the request, repository instructions, and relevant code. Use one Markdown plan file in the project's chosen planning location. Use the five headings below verbatim. Put each numbered check in Proof per step and the progress summary in Status. For a trivial standalone edit, carry it out directly when authorized. For a plan-only request, stop after writing the plan. Work sequentially in the current session by default. Delegate only when explicitly requested and company policy allows it.

## Goal

State the user-visible outcome, scope boundaries, and acceptance condition in a few lines.

## Steps

List numbered, independently checkable outcomes in dependency order. Under each step, name the code or workflow involved and its prerequisites. Put reversible groundwork before dependent changes. Include documentation, migration, rollout, or cleanup steps when the outcome depends on them.

## Proof per step

For each step number, record the command, scenario, or artifact to inspect and the expected observable result. For behavior fixes, choose a check that could fail on the old behavior. For a cross-client change, verify the affected paths individually. Include an end-to-end acceptance check through the normal entry point.

## Risks

Name concrete failure modes or open decisions that can change the plan. Pair each with a mitigation, rollback, or decision deadline. For a migration, cover interruption, resume, and how to verify the resulting data.

## Status

Start with every step pending. During execution, update this file with the current step, any blocker, and links or outputs from completed checks. Update later steps when a dependency changes. Mark a step complete after its proof passes. At the end, compare the result with the goal and list any verification still pending.
