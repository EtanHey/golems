# Contributing

Thanks for your interest in contributing!

## Development Workflow

1. **Fork the repo** and create a branch from the default branch
2. **Choose real proof.** Prove it the cheapest real way, with the proof its change kind owes: [Pick the proof](skills/golem-powers/pr-loop/SKILL.md#pick-the-proof) (prompt or skill text → eval table, regression → a real-CLI ratchet row in repos with a ratchet table, otherwise a fail-first test on real code, race → fail-first race test or TLA+/TLC, daemon or protocol → real-client session on the real binary). The proof must be able to fail on the old behaviour. No test file is required per edit. Mock-green is not live-green.
3. **Run focused tests** for your change. GitHub runs the full suites when the PR is ready.
4. **Keep commits focused** — one logical change per commit, conventional format (`feat:`, `fix:`, `docs:`)
5. **Open a PR** against the default branch

## Pull Request Process

1. Create a PR with a clear description of what and why, and fill in the PR template's checks
2. Six checks must pass on the PR's latest commit before it can merge: Publish Boundary Guard, Package test suite (bun), Python skill test suites, Check PR size label truth, Secret Scanning, and No new tracked docs.local. The other CI jobs run on every PR too; fix a red one before asking for review
3. Reviews are agent-assisted, and the maintainer merges. No review bot runs on this repo
4. PRs are merged with a merge commit (not squashed), so each commit stays traceable

### Secret Scanning

TruffleHog scans offline and reports unverified matches, including expired keys and samples.
Never test a match with its provider. Revoke and rotate real credentials.
For a reviewed sample, `scripts/ci/secret-scan-exceptions.json` pairs the exact detector and
repository-relative path with the lowercase SHA-256 of the UTF-8 match (`RawV2` when nonempty,
otherwise `Raw`, without a trailing newline). Keep the value out of logs and review comments.
Full scans flag unused entries for cleanup. Missing or malformed exception data fails the check.

## First-time Contributors

- **No CLA required**: your contributions are licensed under the repository's license by submitting them
- If someone invited you, or you agreed the approach in an issue first, add `Vouched-by: @username` to your PR description

## AI Contributions

This project uses AI coding tools extensively. When AI agents contribute code:

- Credit them with a `Co-Authored-By:` trailer. Use one model-only trailer per co-authoring model: `Co-Authored-By: <Model> <noreply@anthropic.com>` for Claude, or `Co-Authored-By: <Model> <noreply@example.com>` for Codex (replace the example address with the repo's actual co-author address); your tool's standard trailer is fine
- AI-generated code goes through the same review process as human code
- No distinction in quality standards: all code must pass the required checks and review

## Reporting Issues

Open an issue from the [bug report or feature request form](https://github.com/EtanHey/golems/issues/new/choose): what you expected, what happened, steps to reproduce, and your environment (OS, runtime versions). Report security vulnerabilities privately, as [SECURITY.md](SECURITY.md) describes, never in a public issue.

## Code of Conduct

This project follows the [Contributor Covenant 2.1](CODE_OF_CONDUCT.md). Report conduct problems through the private channel it names.

## License

By contributing, you agree that your contributions will be licensed under the license in this repository's `LICENSE` file.

## Golems specifics

Golems is open source under Apache 2.0.

### Getting Started

```bash
git clone https://github.com/EtanHey/golems.git
cd golems
bun install
```

### Tests

- Pushes check touched tests and guarded ratchet rows. GitHub runs the full suites when the PR is ready. Run `bun run test` for the full package suite by hand. On a Mac with the heavy-slot helper it waits for a free slot first; without the helper it prints one line and runs right away. It always covers every package: for one file run `bun test --no-env-file ./packages/<package>/<file>`, which takes no slot.
- CI runs the package suite, the Python skill suites, the script suites, and the blocking bats suites on every PR.
- Package tests live in `packages/<package>/src/__tests__/`: `src/foo.ts` is tested by `src/__tests__/foo.test.ts`.
- Python tests never show or hand on the parent environment. (1) The root `pytest.ini` sets `--tb=short`, and the root `conftest.py` refuses `--showlocals`/`-l`, `--full-trace` and `--tb=long|auto|native`: those styles print each frame's arguments or locals, so a helper's `env` argument would land in the log. CI, the pre-push suites and a plain local `pytest` anywhere in the repo all pick up this config. (2) A test or fixture that starts a subprocess passes a minimal environment built from an allow-list (`PATH`, `HOME` pointed at the test's scratch home, `LANG`, `TMPDIR`, plus the variables the test sets), never `os.environ`, a copy of it, or no `env=` at all. The ratchet row `test-subprocess-parent-env` (`scripts/ratchet/test-subprocess-env.py`) counts the sites that still do, plus any pytest run whose traceback shows a synthetic marker; it only goes down. Incident: second instance after w25r2/suite.log; 17 Dec 2026, a child's pytest traceback on golems #1631; the thread is never read by any reader lane.

### Code Style

- TypeScript for all new code
- No `any` types — use proper interfaces
- Use `@golems/shared` for Supabase, LLM, and notification utilities

### repoGolem secret backends

Backends use varlock's plugin API under Bun. Start with the
[adapter template and contract](scripts/repogolem/adapters/TEMPLATE/README.md)
and the repo-local 1Password plugin as the worked single-batch example.
Keep secret values and personal settings in private provider storage or an
owned `0600` values file outside every git work tree. Declare only names,
sensitivity and optional provider references in schemas. Bare dotfiles repos
using `--work-tree=$HOME` are not detected by the `.git` ancestor check. Review the
[varlock plugin guide](https://varlock.dev/guides/plugins/) and
[upstream contributor guide](https://github.com/dmno-dev/varlock/blob/main/CONTRIBUTING.md).
