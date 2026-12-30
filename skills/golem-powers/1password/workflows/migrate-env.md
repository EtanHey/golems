# Migrate .env Workflow

Instructions for migrating .env files to 1Password.

---

## 🌟 RECOMMENDED: 1Password Environments (UI)

**Best for most users** - No CLI commands needed, secrets never written to disk.

[Official Docs →](https://developer.1password.com/docs/environments/)

### Step 1: Create Environment in 1Password App

1. Open **1Password app** (not CLI)
2. Navigate: **Developer** → **Environments** → **Create Environment**
3. Name it (e.g., "myproject" or "dev")

### Step 2: Import Your .env

Two options:
- **Import file**: Click "Import" → Select your `.env` file
- **Manual add**: Click "+" to add variables one by one

### Step 3: Set Mount Destination

1. Go to **Destinations** tab
2. Click **Add Destination**
3. Set path: `.env.local` (or wherever your app reads from)
4. Save

### Step 4: Activate

1. Ensure 1Password app is running
2. The destination file is now a **named pipe** (not a real file)
3. Your app reads secrets in real-time from 1Password

### Verify It Works

```bash
# The mount is a named pipe, not a file; never print it (it holds the secrets)
test -p .env.local && echo "named pipe: the 1Password mount is live"

# Your app should work normally
npm run dev
```

### Important Notes

- **Edits in UI only** - Don't edit the mounted file directly; edit in 1Password
- **Needs 1Password running** - Mount only active when app is open
- **Named pipe** - File is a pipe, not stored on disk
- **Beta limitation** - `op env list` won't show UI-created environments

---

## CLI Migration (Automation/CI/CD)

Use CLI-based migration when:
- Automating migration in scripts or CI/CD
- Need `.env.template` with `op://` references for team sharing
- Can't use 1Password desktop app (headless servers)

### Quick Migration (Script)

For automated migration with project/service nesting:

Run:
```bash
bash ~/.claude/skills/1password/scripts/migrate-env.sh .env --dry-run
```

If dry-run looks good:
```bash
bash ~/.claude/skills/1password/scripts/migrate-env.sh .env
```

---

## Manual CLI Migration

### Step 1: Verify prerequisites

Run:
```bash
op account list
```

If error: See [troubleshoot.md](troubleshoot.md)

### Step 2: Check target vault

Run:
```bash
op vault list
```

Identify vault name (usually "Private").

### Step 3: Identify project name

Use current directory name:
```bash
basename $(pwd)
```

### Step 4: Read .env and categorize

For each KEY=VALUE pair, detect service:

| Key prefix | Service folder |
|------------|----------------|
| `ANTHROPIC_*` | anthropic |
| `OPENAI_*` | openai |
| `SUPABASE_*` | supabase |
| `DATABASE_*`, `DB_*` | db |
| `STRIPE_*` | stripe |
| `AWS_*` | aws |
| `VERCEL_*` | vercel |
| `GITHUB_*` | github |
| `LINEAR_*` | linear |
| `FIGMA_*` | figma |
| Other | misc |

### Step 5: Create items

For each secret, run:
```bash
op item create --category "Password" \
  --title "{project}/{service}/{normalized_key}" \
  --vault "Private" \
  "password={value}"
```

Example:
```bash
# ANTHROPIC_API_KEY=sk-ant-...
op item create --category "Password" \
  --title "myapp/anthropic/API_KEY" \
  --vault "Private" \
  "password=sk-ant-..."
```

### Step 6: Generate .env.template

Create template with op:// references:
```bash
# Original: ANTHROPIC_API_KEY=sk-ant-...
# Template: ANTHROPIC_API_KEY=op://Private/myapp/anthropic/API_KEY/password
```

Write to .env.template:
```bash
echo "ANTHROPIC_API_KEY=op://Private/myapp/anthropic/API_KEY/password" >> .env.template
```

---

## Using .env.template

### Main route: op run (Etan's own interactive sessions only; agents load ~/.config/golems/*.env instead, since each op call is a Touch ID prompt)

Run a command with the secrets in its environment:
```bash
op run --env-file ".env.template" -- npm run dev
```

No resolved file is written, and nothing is run as shell code.

### Only if a tool needs a file on disk: op inject

Use this when the tool cannot read environment variables. Example: `myapp` reads a YAML config. Its template, `config.yml.tpl`, quotes each reference:
```yaml
db_password: "{{ op://app-prod/db/password }}"
```

```bash
mkdir -p "$HOME/.config/myapp" &&
  chmod 700 "$HOME/.config/myapp" &&
  op inject --strict -i "./config.yml.tpl" -o "$HOME/.config/myapp/config.yml" &&
  myapp --config "$HOME/.config/myapp/config.yml"
```

- The output path is outside every repo. Never write it inside a repo folder, git-ignored or not.
- `--strict` writes nothing if a value could change the file's structure, and `&&` then stops `myapp` from starting with an old file.
- Never `source` the result: `op inject` copies values as they are, so the shell would run them as code.
- Delete the file when the tool no longer needs it.

---

## Handle Global Variables

Some vars are global (not project-specific):

- `EDITOR`, `VISUAL`
- `GIT_AUTHOR_NAME`, `GIT_AUTHOR_EMAIL`, `GIT_COMMITTER_NAME`, `GIT_COMMITTER_EMAIL`
- `PATH`, `HOME`, `USER`, `SHELL`, `TERM`, `LANG`, `LC_ALL`

The script keeps each full key under `_global/misc/`.
```bash
# EDITOR=vim → _global/misc/EDITOR
# GIT_AUTHOR_EMAIL=me@example.com → _global/misc/GIT_AUTHOR_EMAIL
```

---

## Handle Existing Items

### Check if item exists

Run:
```bash
op item get "{project}/{service}/{key}" --vault "Private" 2>/dev/null && echo "EXISTS" || echo "NEW"
```

### Update existing item

Run:
```bash
op item edit "{project}/{service}/{key}" --vault "Private" "password={new-value}"
```

---

## Verify Migration

### Step 1: Check items created

Run:
```bash
op item list --vault "Private" | grep "^myproject/"
```

### Step 2: Test template

Run:
```bash
op run --env-file .env.template -- true >/dev/null 2>&1
```

Check the exit status. Zero means the template resolved.

### Step 3: Test application

Run:
```bash
op run --env-file=.env.template -- echo "Test passed"
```

---

## Rollback Migration

If something went wrong:

### Delete created items

Run:
```bash
op item list --vault "Private" | grep "^myproject/" | while read line; do
  item=$(echo "$line" | awk '{print $1}')
  op item delete "$item" --vault "Private"
done
```

### Restore .env

If you still have the original .env, no action needed.

---

## Troubleshooting

**"not signed in" error?**
- Run: `op signin`
- See [troubleshoot.md](troubleshoot.md)

**Item already exists?**
- Script prompts before overwriting
- Manual: Use `op item edit` to update

**Missing vault?**
- Check vault name with `op vault list`
- Vault names are case-sensitive

**Template doesn't work?**
- Verify op:// path matches item title exactly
- Check field name (usually "password")
