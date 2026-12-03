# Golems Base Rules

## Code Comments

Code carries no comments unless the code cannot say it: a non-obvious constraint, a workaround with its link, a suppression
with its reason. No AI-facing markers, no restating what the code does, no doc comments by default.

## TypeScript Safety

- **NEVER** use non-null assertions (`!`) without validation — always check + throw
- Validate external data (env vars, API responses, user input)

## Formatting

- **NEVER format the whole project** unless explicitly asked
- Only format code you are actively modifying

## Architecture Decisions

Document in `docs/architecture/` as Markdown. Search past decisions via BrainLayer: `brain_search(query="topic")`.
