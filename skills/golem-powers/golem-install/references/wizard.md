# Fresh-Machine Wizard (full procedure)

> Absorbed from the former `wizard` skill; `../SKILL.md` § Fresh-machine wizard is the summary.
> Automated fresh-machine setup. Checks prerequisites, writes role-aware config, installs artifacts, clones only explicitly checkout-backed repos, wires MCP servers, verifies connections.

## CARDINAL RULE

**ALL opt-in features are OFF by default.** The user must explicitly enable each one. No surprises, no unsolicited actions.

---

## Step 1: Check Prerequisites

Run all checks in parallel where possible:

```bash
for cmd in brew node bun claude gh git; do
  path=$(which $cmd 2>/dev/null)
  if [ -n "$path" ]; then
    version=$($cmd --version 2>/dev/null | head -1)
    echo "  $cmd : $path ($version)"
  else
    echo "  $cmd : NOT FOUND"
  fi
done
```

### Required Tools

| Tool | Required? | Install if missing |
|------|-----------|-------------------|
| `git` | **YES** | `xcode-select --install` (macOS) or `sudo apt install git` |
| `brew` | **YES** (macOS) | `/bin/bash -c "$(curl -fsSL https://raw.githubusercontent.com/Homebrew/install/HEAD/install.sh)"` |
| `node` | **YES** | `brew install node` or `nvm install --lts` |
| `bun` | **YES** | `brew install oven-sh/bun/bun` or `curl -fsSL https://bun.sh/install \| bash` |
| `claude` | **YES** | `brew install claude` or `npm install -g @anthropic-ai/claude-code` |
| `gh` | **YES** | `brew install gh` then `gh auth login` |

**If any required tool is missing:** List what's missing, provide install commands, and ask the user to install them before continuing. Do NOT proceed without all 6 tools.

**After gh is confirmed installed, verify auth:**
```bash
gh auth status
```
If not authenticated, guide the user through `gh auth login`.

---

## Step 2: Read or Create ~/.golems/config.yaml

Check if config exists:

```bash
cat ~/.golems/config.yaml 2>/dev/null
```

### If config.yaml EXISTS:

1. Display the current config to the user (machineRole, reposPath, tools, features, contextProfiles)
2. Validate it: `bash "<reposPath>/golems/scripts/sync/sync-config.sh" --validate` (substituting the actual reposPath from config)
3. If `machineRole` is missing or is not exactly `workspace` or `daemon-host`, refuse all cloning and ask the machine-role question below. Write the explicit answer before continuing.
4. Ask: **"Config found. Use it as-is, or reconfigure?"**
5. If use as-is -> jump to Step 3 (classify repos)
6. If reconfigure -> continue below

### If config.yaml DOES NOT EXIST:

Create it interactively:

1. **Ask for machine role** — there is no default:
   - `workspace`: development machine; explicitly checkout-backed repos may be cloned
   - `daemon-host`: installed artifacts only; repository cloning is forbidden
   - Do not infer the role from hostname, existing directories, or an absent value.

2. **Ask for workspace root** (parent dir for repos, e.g., `~/Gits`):
   - Validate the path exists: `ls -d "<expanded_path>" 2>/dev/null`
   - If invalid -> re-ask. Do NOT proceed with nonexistent path.
   - Expand `~` to full path before writing.

3. **Detect tool paths** (store absolute paths for launchd compatibility):
   ```bash
   which claude && which gh && which bun && which node && which git
   ```

4. **Ask about features** (all OFF by default):

   | Feature | Default | Description |
   |---------|---------|-------------|
   | `emailGolem` | **OFF** | Email triage and scoring |

5. **Write the config:**
   ```bash
   mkdir -p ~/.golems
   ```

   Write `~/.golems/config.yaml` with this structure:
   ```yaml
   # Golems Configuration
   machineRole: "<workspace-or-daemon-host>"
   reposPath: "<workspace_root>"
   stateDir: "<home>/.golems-zikaron"

   tools:
     claude: "<path>"
     gh: "<path>"
     # ... other detected tools

   features:
     emailGolem: false

   mcpServers:
     brainlayer:
       command: socat
       args: ["STDIO", "UNIX-CONNECT:/tmp/brainbar.sock"]
     supabase:
       command: npx
       args: ["-y", "@supabase/mcp-server-supabase@latest"]
       env:
         SUPABASE_ACCESS_TOKEN: "<token-or-op-ref>"

   contextProfiles:
     # Repeat this shape for every cloned repo — user adds more later
     <repo>:
       mcps:
         allow: [brainlayer]
         block: [cmuxlayer]
   ```

   Every profile must include `mcps.block: [cmuxlayer]` and exclude it from `allow`.
   `scripts/sync/mcp_policy.py` applies this default to every profile before MCP generation,
   including profiles from older configs; sync never writes that normalization back to the source YAML.

   Secrets go in a server's `env`, never its `args`: args (with `${VAR}` expanded) are visible to every local process through `ps`, and `sync-config.sh` rejects a secret-bearing arg.

   Show the written config to the user for confirmation.

---

## Step 3: Install Artifacts or Clone Checkout-Backed Repos

`release-gate.json` is the only repository/artifact classification. Do not maintain another repo list in this skill. The installed golem-install bundle includes the helper and a copy of that manifest; a golems checkout uses the root manifest directly. If either installed file is absent, stop and install/update the complete bundle from `INSTALL_PROMPT.md` — do not reconstruct a repo list in prose.

Read `machineRole`, then run the decision helper from the loaded golem-install directory:

```bash
MACHINE_ROLE=$(python3 -c "import yaml; print(yaml.safe_load(open('$HOME/.golems/config.yaml')).get('machineRole', ''))")
bun <golem-install-dir>/scripts/repo-action.mjs "$MACHINE_ROLE"
```

The helper enumerates `release-gate.json` and returns one action per entry:

- `INSTALL`: never clone. Install or update the named artifact. When the helper returns `installCommand`, use that command (golems uses the nightly release bootstrap); if installation cannot be completed, report it as manual setup.
- `CLONE`: permitted only for an artifact with `kind:"none"` on a `workspace` machine. Confirm `reposPath` exists, then clone only if the checkout is missing.
- `REFUSE`: do not clone. Show the helper's reason.

An absent or unrecognised `machineRole` makes the helper return `REFUSE` for every repository and exit non-zero. A repository absent from `release-gate.json` is unclassified and must also be refused, not guessed.

**Only for a `CLONE` result whose checkout is missing:**
```bash
cd "$REPOS_PATH"
gh repo clone <owner/repo>
```

For golems, `INSTALL` uses the bootstrap command from `release-gate.json`.
Add `~/.golems/bin` to PATH after installation. It links Claude/Codex skills and
installs CLI wrappers; hook installation remains a separate step.

### Install Codex subagent defaults

Install the versioned Codex fragment and named agents after the golems artifact is available. In a
checkout, `config/codex/` is the source of truth. In the standalone golem-install bundle, use the bundled
copy downloaded by `INSTALL_PROMPT.md`:

```bash
bun <golem-install-dir>/scripts/install-codex-config.mjs \
  --source-dir <golems-checkout-or-golem-install-dir>/config/codex
```

The installer renders top-level `model`, `[agents].default_subagent_model`, and packet's model
through the model-role resolver: parent/recon use `codex.implement`; the default child/packet
use `codex.subagent.mechanical` under Etan’s 2026-10-04 internal-use exception. The installer also adds
`shell_environment_policy.ignore_default_excludes = false` to enable Codex's built-in shell environment exclusions.
An explicit `true` stops setup before any writes. Other config keys are preserved.
Changed files receive exclusive content-addressed backups before atomic
replacement; repeating the install with identical content does no writes. Agent files are rendered
and backed up too. Standalone bundles must include the resolver, its validator, and both role files
listed in `INSTALL_PROMPT.md`. Symlinked configs (including dangling links) and BOM-bearing
configs refuse before writes; the link and target remain untouched. Never replace the whole user config.
Do not use `bun --check` as a syntax check for this installer: Bun executes the entrypoint. Import it
through the focused test, or run the installer only when an actual install is intended.

---

## Step 4: Run sync-config.sh

Wire MCP servers across all repos using the config.yaml source of truth:

```bash
bash "$REPOS_PATH/golems/scripts/sync/sync-config.sh" --diff
```

Show the diff output to the user. Ask:
> "This is what sync-config.sh will change. Apply these changes?"

If yes:
```bash
bash "$REPOS_PATH/golems/scripts/sync/sync-config.sh" --enforce
```

If sync-config.sh is not available (for example, golems has no checkout at `reposPath`), skip this step and note it in the final report. Never clone an unclassified repository to obtain it.

---

## Step 5: Create .claude.local.md in Each Repo

For each existing checkout in `reposPath` that has a `CLAUDE.md`, create a `.claude.local.md` with machine-specific paths. Do not create a checkout to perform this step.

```bash
for repo_path in "$REPOS_PATH"/*; do
  repo=$(basename "$repo_path")
  if [ -f "$repo_path/CLAUDE.md" ] && [ ! -f "$repo_path/.claude.local.md" ]; then
    echo "Creating .claude.local.md for $repo"
  fi
done
```

Template for `.claude.local.md`:
```markdown
# Local Machine Config (not committed)

## Paths
- Repos: <reposPath>
- State: <stateDir>
- Config: ~/.golems/config.yaml

## Tools
- claude: <path>
- gh: <path>
- bun: <path>

## Environment
- Platform: <uname -s>
- Shell: <echo $SHELL>
- Node: <node --version>
- Bun: <bun --version>
```

**IMPORTANT:** Check `.gitignore` includes `.claude.local.md` in each repo. If not, warn the user to add it.

---

## Step 6: Verify BrainLayer MCP Connection

Check if BrainLayer is running:

```bash
# Check if BrainBar socket exists
ls -la /tmp/brainbar.sock 2>/dev/null

# Check if BrainBar process is running
pgrep -f BrainBar 2>/dev/null || pgrep -f brainbar 2>/dev/null
```

### If BrainBar socket exists:

Test the MCP connection by calling `brain_search` with a simple query:
```
brain_search(query="test connection", limit=1)
```

- If it returns results (even empty) -> BrainLayer is connected
- If it errors -> report the error, suggest restarting BrainBar

### If BrainBar is NOT running:

Report:
> "BrainLayer MCP is not available. BrainBar daemon is not running.
> To start: open /Applications/BrainBar.app
> Skills that use memory (coach, catchup, research) will have reduced functionality."

Do NOT block setup on BrainLayer — it's optional but recommended.

---

## Step 7: Final Report

Display a summary of everything that was configured:

```
=== Golems Setup Complete ===

Prerequisites:
  brew    : $(brew --prefix)/bin/brew (4.x)
  node    : $(brew --prefix)/bin/node (v22.x)
  bun     : $(brew --prefix)/bin/bun (1.x)
  claude  : ~/.local/bin/claude (1.x)
  gh      : /usr/local/bin/gh (2.x)
  git     : /usr/bin/git (2.x)

Config:       ~/.golems/config.yaml
Machine role: <actual machineRole from config>
Workspace:    <actual reposPath from config>
State dir:    <actual stateDir from config>

Release-gate actions:
  <repo> : <INSTALL | CLONE | REFUSE> — <actual outcome or failure>; <helper reason>
  <repo> : <INSTALL | CLONE | REFUSE> — <actual outcome or failure>; <helper reason>

MCP Servers:   <actual sync-config outcome>
.claude.local: <actual created/skipped/failed counts>

BrainLayer:    CONNECTED (BrainBar running)

Skills:        Symlinked from golems/skills/golem-powers/
Codex agents:  <actual config merge and recon/packet copy outcome>

=== Manual Setup Needed ===
  - [ ] Configure Supabase access token in config.yaml
  - [ ] Set up 1Password: op account list
```

Render one release-gate line for every helper result. Do not replace `REFUSE`, failed installs, or skipped actions with a success sample. List anything that needs manual setup — secrets, tokens, artifacts, or services that could not be configured.

---

## Anti-Patterns

- **NEVER** enable features without explicit user consent
- **NEVER** write config with an invalid/nonexistent workspace path
- **NEVER** overwrite existing config without asking first
- **NEVER** replace `~/.codex/config.toml` wholesale. Merge the managed model and shell policy keys.
- **NEVER** proceed without all 6 required tools installed
- **NEVER** clone repos without confirming the workspace path exists
- **NEVER** clone when `machineRole` is missing, unrecognised, or `daemon-host`
- **NEVER** clone an installable or unclassified repository; obey the helper result from `release-gate.json`
- **NEVER** run scripts/sync/sync-config.sh --enforce without showing --diff first
- **NEVER** block setup on BrainLayer — it's optional
- **NEVER** commit .claude.local.md — it's machine-specific

## Composability

This skill is invoked by:
- `/golem-install` in Claude Code ("wizard", "setup", "new machine")
- `INSTALL_PROMPT.md` paste into a Claude session
- Fresh machine setup flow

It uses:
- `scripts/sync/sync-config.sh` from the golems checkout
- `config.yaml` as single source of truth
- BrainLayer MCP for connection verification
