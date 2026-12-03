# Golems Base Rules

## TypeScript Safety

- **NEVER** use non-null assertions (`!`) without validation — always check + throw
- Validate external data (env vars, API responses, user input)

## Formatting

- **NEVER format the whole project** unless explicitly asked
- Only format code you are actively modifying

## Architecture Decisions

Document in `docs/architecture/` as Markdown. Search past decisions via BrainLayer: `brain_search(query="topic")`.
