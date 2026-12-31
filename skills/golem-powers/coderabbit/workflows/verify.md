# Verify Workflow (Ralph Integration)

Fast verification for Ralph V-* stories. Runs before full verification to catch obvious issues cheaply.

## Purpose

- Reduce Claude API costs
- Catch bugs before full verification
- Fast feedback loop (seconds, not minutes)

## Quick Start

For quick verification, use the review script:

```bash
./scripts/review.sh
```

Or for committed changes (Ralph integration):

```bash
cr review --committed
```

## Steps

### Step 1: Run quick verification

```bash
cr review --committed
```

Stop if the review is incomplete.

### Step 2: Parse results

Check for:
- **CRITICAL** or **HIGH** severity → FAIL, fix required
- **MEDIUM** severity → Review, may need fix
- **LOW** or clean → PASS, proceed to full verification; routing: see `/agent-routing` § Routing rules (SSOT)

### Step 3: Decision

**If issues found:**
```
CodeRabbit found issues:
- [CRITICAL] SQL injection in user input handler
- [MEDIUM] Unused variable 'temp'

Fix these before full verification.
```

**If clean:**
```
CodeRabbit pre-check passed. Proceeding to full verification.
```

## For Ralph V-* Stories

Add to acceptance criteria:
```json
{"text": "CodeRabbit pre-check passes (cr review --committed)", "checked": false}
```

## Related Scripts

| Script | Purpose |
|--------|---------|
| `./scripts/review.sh` | Full review with Markdown output |
| `./scripts/security.sh` | Security-focused scan |
| `./scripts/pr-ready.sh` | Comprehensive PR check |
