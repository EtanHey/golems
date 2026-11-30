// Fail-first tests for scripts/ci/ui-skills-check.mjs: a UI diff must name both design skills.
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { spawnSync } from 'node:child_process';
import { mkdtempSync, mkdirSync, writeFileSync, rmSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join, resolve } from 'node:path';

const CHECKER = resolve('scripts/ci/ui-skills-check.mjs');
const FRONTEND = '- `frontend-design:frontend-design`: set the panel type scale and the two-column desktop layout.';
const EMIL = '- `emil-design-eng`: shaped the copy button press state and the toast exit timing.';
const BOTH = `## Summary\nNew panel.\n\n## Design skills\n${FRONTEND}\n${EMIL}\n\n## Tests\nran them\n`;
const UI = ['site/components/Panel.tsx'];

function check(body, files = UI) {
  return spawnSync(process.execPath, [CHECKER, '--json-stdin'], { input: JSON.stringify({ body, files }), encoding: 'utf8' });
}

test('UI diff without the section fails and names what is missing', () => {
  const result = check('## Summary\nNew panel.\n');
  assert.equal(result.status, 1);
  assert.match(result.stderr, /missing a "## Design skills" section/);
  assert.match(result.stderr, /site\/components\/Panel\.tsx/);
});

test('UI diff with only one skill fails, naming the missing one', () => {
  for (const [line, missing] of [[EMIL, 'frontend-design:frontend-design'], [FRONTEND, 'emil-design-eng']]) {
    const result = check(`## Design skills\n${line}\n`);
    assert.equal(result.status, 1, line);
    assert.ok(result.stderr.includes(`\`${missing}\``), result.stderr);
  }
});

test('both skills named without a where sentence fails', () => {
  const empties = [
    '## Design skills\n- `frontend-design:frontend-design`\n- `emil-design-eng`\n',
    '## Design skills\n- `frontend-design:frontend-design`: used\n- `emil-design-eng`: loaded\n',
    '## Design skills\n- `frontend-design:frontend-design`: <where it shaped a choice>\n- `emil-design-eng`: <where it shaped a choice>\n',
    '## Design skills\n- `frontend-design:frontend-design`: TODO fill in where this shaped things\n' + EMIL + '\n',
    'Loaded frontend-design:frontend-design and emil-design-eng for the panel layout and the button states.\n',
  ];
  for (const body of empties) {
    const result = check(body);
    assert.equal(result.status, 1, body);
    assert.match(result.stderr, /UI skills missing:/);
  }
});

test('both skills with where sentences pass', () => {
  const result = check(BOTH);
  assert.equal(result.status, 0, result.stderr);
  assert.match(result.stdout, /both design skills named/);
});

test('accepted shape variants: no backticks, dash separator, * bullets, Codex frontend-design route', () => {
  const body = '## Design skills\n* frontend-design — set the panel type scale and the two-column desktop layout.\n' +
    '- emil-design-eng - shaped the copy button press state and the toast exit timing.\n';
  assert.equal(check(body).status, 0);
});

test('unfilled template comments, code fences and other sections do not count', () => {
  assert.equal(check(`<!--\n${BOTH}\n-->`).status, 1);
  assert.equal(check('```md\n' + BOTH + '```\n').status, 1);
  // Bullets after the next level-2 heading belong to that section, not to Design skills.
  assert.equal(check(`## Design skills\n${FRONTEND}\n\n## Notes\n${EMIL}\n`).status, 1);
  // A level-3 sub-heading stays inside the section.
  assert.equal(check(`## Design skills\n### Holistic\n${FRONTEND}\n### Interaction\n${EMIL}\n`).status, 0);
});

test('non-UI diffs pass without the section', () => {
  for (const files of [[], ['scripts/ci/pr-loop-record.mjs'], ['README.md', 'skills/golem-powers/pr-loop/SKILL.md']]) {
    const result = check('', files);
    assert.equal(result.status, 0, files.join(','));
    assert.match(result.stdout, /not a UI diff/);
  }
});

test('UI path list: what counts and what never counts', async () => {
  const { isUiPath } = await import(CHECKER);
  const ui = ['src/App.tsx', 'x/Button.jsx', 'a/b.vue', 'a/b.svelte', 'styles/main.css', 'a/theme.scss', 'docs/index.html',
    'brain-bar/Sources/BrainBar/BrainBarSettingsView.swift', 'brain-bar/Sources/BrainBar/BrainBarDriveAuthViews.swift',
    'flow-bar/Sources/VoiceBarUI/AudioLevelMonitor.swift', 'audio-dashboard/app/src/main.ts', 'site/app/page.ts',
    'src/dashboard/server-view.ts', 'packages/x/components/icon.svg', 'web/routes.ts', 'brain-bar/Sources/BrainBar/Views/Components/Dot.swift'];
  const notUi = ['bun.lock', 'site/package-lock.json', 'app/yarn.lock', 'pnpm-lock.yaml', 'flow-bar/Package.resolved',
    'site/dist/app.css', 'site/.next/page.html', 'node_modules/x/a.tsx', 'site/components/app.min.css', 'site/app/main.css.map',
    'site/components/Button.test.tsx', 'site/components/__tests__/a.tsx', 'skills/x/evals/fixtures/card.html',
    'skills/x/vendor/agent-html/t.html', 'site/components/README.md', 'scripts/ci/check.mjs', 'brain-bar/Sources/BrainBar/Store.swift',
    'src/types.generated.ts', 'site/app/env.d.ts'];
  for (const path of ui) assert.equal(isUiPath(path), true, path);
  for (const path of notUi) assert.equal(isUiPath(path), false, path);
});

test('git mode: base...head diff decides, body from a file; deletions count', () => {
  const repo = mkdtempSync(join(tmpdir(), 'ui-skills-'));
  const git = (...args) => {
    const r = spawnSync('git', ['-c', 'user.name=t', '-c', 'user.email=t@example.invalid', '-c', 'core.hooksPath=/dev/null',
      '-c', 'commit.gpgsign=false', ...args], { cwd: repo, encoding: 'utf8' });
    assert.equal(r.status, 0, r.stderr);
    return r.stdout.trim();
  };
  try {
    git('init', '-q');
    mkdirSync(join(repo, 'site/components'), { recursive: true });
    writeFileSync(join(repo, 'site/components/Panel.tsx'), 'export {}\n');
    writeFileSync(join(repo, 'notes.txt'), 'a\n');
    git('add', '.'); git('commit', '-qm', 'base');
    const base = git('rev-parse', 'HEAD');
    writeFileSync(join(repo, 'notes.txt'), 'b\n');
    git('commit', '-qam', 'docs only');
    const docsHead = git('rev-parse', 'HEAD');
    git('rm', '-q', 'site/components/Panel.tsx'); git('commit', '-qm', 'remove panel');
    const uiHead = git('rev-parse', 'HEAD');
    const empty = join(repo, 'empty.md');
    const both = join(repo, 'both.md');
    writeFileSync(empty, 'no section\n');
    writeFileSync(both, BOTH);
    const run = (head, file) => spawnSync(process.execPath, [CHECKER, '--base', base, '--head', head, '--body-file', file], { cwd: repo, encoding: 'utf8' });
    assert.equal(run(docsHead, empty).status, 0);
    assert.equal(run(uiHead, empty).status, 1);
    assert.equal(run(uiHead, both).status, 0);
  } finally {
    rmSync(repo, { recursive: true, force: true });
  }
});

test('bad input exits 2, never 0', () => {
  assert.equal(spawnSync(process.execPath, [CHECKER], { encoding: 'utf8' }).status, 2);
  assert.equal(spawnSync(process.execPath, [CHECKER, '--json-stdin'], { input: 'not json', encoding: 'utf8' }).status, 2);
  assert.equal(spawnSync(process.execPath, [CHECKER, '--json-stdin'], { input: '{"body":"","files":"a.tsx"}', encoding: 'utf8' }).status, 2);
});
