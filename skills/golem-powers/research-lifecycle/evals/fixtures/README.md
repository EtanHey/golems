# Retired API verifier fixture

`legacy-api-verifier.mjs` preserves the retired headless launcher solely for the
offline `../verify-section.test.mjs` regression suite. That suite supplies a fake
`claude` executable and a synthetic credential; it makes no provider call.
There are no production callers. Do not use this fixture for research or live
evals. Real evals use the skill-creator eval cell and its auth policy.

The production `scripts/verify-section.mjs` entry point and coordinator API-key
recipe were removed. Ordinary section verification uses visible T3 children.
The fixture retains auth/model/leak/cleanup regressions and now preserves a
sanitized child exit/signal and diagnostic line instead of discarding the cause.
