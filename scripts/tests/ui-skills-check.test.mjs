// Fail-first tests for scripts/ci/ui-skills-check.mjs: a UI diff must name both design skills.
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { spawnSync } from 'node:child_process';
import { chmodSync, mkdtempSync, mkdirSync, writeFileSync, rmSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { delimiter, join, resolve } from 'node:path';

const CHECKER = resolve('scripts/ci/ui-skills-check.mjs');
const FRONTEND = '- `frontend-design:frontend-design`: set the Panel.tsx type scale to 14/20 px and the two-column desktop layout.';
const EMIL = '- `emil-design-eng`: shaped the copy button press state in Panel.tsx and its 150ms ease-out exit.';
const BOTH = `## Summary\nNew panel.\n\n## Design skills\n${FRONTEND}\n${EMIL}\n\n## Tests\nran them\n`;
const UI = ['site/components/Panel.tsx'];
// Real BrainBar file names whose names do not say "View" (review r1 P1); sources trimmed to their UI markers.
const SWIFTUI_SOURCE = 'import SwiftUI\n\nstruct BrainBarDriveRetentionLink: View {\n    var body: some View { Text("Retention") }\n}\n';
const TOKENS_SOURCE = 'import AppKit\n\nenum BrainBarDesignTokens {\n    static let accent = NSColor(srgbRed: 1, green: 0.5, blue: 0, alpha: 1)\n}\n';
const MODEL_SOURCE = 'import Foundation\n\nstruct DriveRetentionPolicy: Codable {\n    var days: Int\n}\n';

const app = 'Sources/BrainBarApp.swift';
const head = 'a'.repeat(40);
const record = 'Loop-record: implementer=codex/build/medium reviewer=claude/check rounds=1/0 defects=0 role=worker';
const section = '## No visible change\nOnly the background check in BrainBarApp.swift gets a different clock.';
const confirmation = `No-visible-change: confirmed head=${head} reviewer=claude/check`;
const comment = { body: confirmation, author_association: 'OWNER', created_at: '2026-01-01T00:00:00Z' };

function background(overrides = {}, mode = '--preflight') {
  const input = { head, body: `${record}\n${section}`, files: [app], comments: [comment],
    contents: { [app]: ['let window: NSWindow?\nCheck(clock)', 'let window: NSWindow?\nCheck()'] },
    ...overrides };
  input.rows = input.files.map(filename => ({ filename, status: 'modified' }));
  return spawnSync(process.execPath, [CHECKER, '--json-stdin', mode], {
    input: JSON.stringify(input), encoding: 'utf8', env: { PATH: process.env.PATH },
  });
}

const pkg = 'site/package.json';
const versions = ['^2.0.1', '^2.0.0'].map(tool => JSON.stringify({ dependencies: { tool } }));
function dependency(files = [pkg], sides = versions) {
  return { files, contents: { [pkg]: sides, [app]: SWIFTUI_SOURCE },
    body: record + '\n## No visible change\nOnly build tooling versions change for the nightly checks in ' + files.join(', ') + '.' };
}

test('dependency versions and sibling scripts share the Swift confirmation in CI and at merge', () => {
  for (const [index, field] of ['dependencies', 'devDependencies', 'optionalDependencies', 'peerDependencies',
    'overrides', 'resolutions'].entries()) {
    const script = 'site/scripts/check.' + ['mjs', 'cjs', 'js', 'ts', 'sh', 'py'][index];
    const sides = ['2', '1'].map(tool => JSON.stringify({ [field]: field === 'overrides' ? { parent: { tool } } : { tool } }));
    const input = dependency([script, pkg, app], sides);
    for (const mode of ['--preflight', '--ci']) {
      const result = background(input, mode);
      assert.equal(result.status, 0, result.stdout + result.stderr);
      assert.equal(background({ ...input, body: input.body.replace(script, 'another') }, mode).status, 1);
    }
  }
});

test('only changed version strings on both sides qualify', () => {
  for (const sides of [undefined, versions.slice(1), [...versions, versions[0]], [versions[0], versions[0]],
    [versions[0], null], [versions[0], 'invalid'], ...[
      { dependencies: {} }, { dependencies: { other: '2' } }, { dependencies: { tool: 2 } },
      ...['', '*', 'x', '1 || X', '2 - *', '>=1 <x'].map(tool => ({ dependencies: { tool } })),
      { dependencies: { tool: '2' }, name: 'new' },
      { dependencies: { tool: 'file:../tool' } }, { dependencies: { tool: '2', extra: '1' } },
    ].map(value => [JSON.stringify(value), versions[1]]),
    ...['scripts', 'config', 'dependencies'].map(field => ['1', '2'].map(value =>
      JSON.stringify({ [field]: { tool: { nested: value } } }))),
    ['{"scripts":{"test":"2"}}', '{"scripts":{"test":"1"}}'],
    ['{"dependencies":{"tool":"2"}}', '{"dependencies":{"tool":"file:../tool"}}'],
    ['{"dependencies":"2"}', '{"dependencies":"1"}'],
    ['{"dependencies":["2"]}', '{"dependencies":["1"]}']]) {
    const input = dependency();
    input.contents[pkg] = sides;
    assert.equal(background(input, '--ci').status, 1, JSON.stringify(sides));
  }
});

test('a script needs its own changed manifest and an allowed path', () => {
  for (const files of [['site/scripts/check.js'], [pkg, 'app/scripts/check.js'], [pkg, 'site/check.js'],
    [pkg, 'site/scripts/check.tsx'], [pkg, 'site/lib/scripts/check.ts'], [pkg, 'site/scripts/sub/check.ts']]) {
    for (const mode of ['--preflight', '--ci']) assert.equal(background(dependency(files), mode).status, 1, files.join());
  }
});

test('JSON reads require a possible exception for the whole UI diff', async () => {
  const { needsContent } = await import(CHECKER);
  const data = 'site/data/catalog.json';
  const script = 'site/scripts/check.js';
  assert.deepEqual(needsContent([pkg, script, 'README.md']), [pkg]);
  assert.deepEqual(needsContent([data, pkg, 'site/package-lock.json']), [data, pkg]);
  assert.deepEqual(needsContent([pkg, data, script]), []);
  assert.deepEqual(needsContent([pkg, 'app/scripts/check.js']), []);
  assert.deepEqual(needsContent([pkg, data, ...UI, app]), [app]);
});

test('CI defers data review only for existing JSON data and eligible versions', () => {
  for (const name of ['catalog', 'theme', 'Tokens/index', 'style', 'colors', 'palette', 'postcss.config',
    'color', 'colour', 'typography', 'spacing', 'font', 'fonts', 'components', 'app', 'pages/home']) {
    const file = 'app/' + name + '.json';
    const input = dependency([pkg, file]);
    input.body = input.body.replace('No visible change', 'Data change only');
    input.contents[file] = ['[1]', '[]'];
    assert.equal(background(input, '--ci').status, name === 'catalog' ? 0 : 1, name);
    input.contents[pkg] = ['{"scripts":{"test":"2"}}', '{"scripts":{"test":"1"}}'];
    assert.equal(background(input, '--ci').status, 1);
  }
  const input = dependency();
  input.body = input.body.replace('No visible change', 'Data change only');
  assert.equal(background(input, '--ci').status, 1);
});

test('a current independent confirmation covers a background change in a source-classified Swift file', () => {
  const result = background();
  assert.equal(result.status, 0, result.stdout + result.stderr);
  assert.equal(result.stdout.trim().split('\n').length, 1);
  for (const detail of ['OK ', app, head, 'claude/check']) assert.ok(result.stdout.includes(detail));
  assert.equal(background({ body: section + '\n\n' + record }).status, 0);
});

test('an absent, stale, same-vendor, untrusted or malformed confirmation leaves both gates in force', () => {
  for (const comments of [[], ...[
    { body: confirmation.replace(head, 'b'.repeat(40)) },
    { body: confirmation.replace('claude/', 'openai/') },
    { body: confirmation.replace('claude/', 'unknown/') },
    { body: 'Notes\n' + confirmation }, { body: confirmation + ' ' },
    { body: confirmation + '\nNo-visible-change: incomplete' }, { author_association: 'NONE' },
  ].map(change => [{ ...comment, ...change }]),
  [comment, { ...comment, body: 'No-visible-change: incomplete', created_at: '2026-01-02T00:00:00Z' }]]) {
    const result = background({ comments });
    assert.equal(result.status, 1, JSON.stringify(comments));
    assert.match(result.stdout, /Design skills/);
    assert.match(result.stdout, /NOT READY: UI visual proof/);
  }
});

test('a spacing change in the same file still needs the reviewer', () => {
  const contents = { [app]: ['import SwiftUI\nVStack(spacing: 8) {}', 'import SwiftUI\nVStack(spacing: 4) {}'] };
  assert.equal(background({ contents, comments: [] }).status, 1);
});

test('any UI path keeps the usual rules at merge and in CI', () => {
  for (const file of ['SettingsView.swift', 'ui/Other.swift', 'Panel.tsx']) {
    for (const mode of ['--preflight', '--ci']) {
      const body = record + '\n' + section.replace('BrainBarApp.swift', app + ' and ' + file);
      assert.equal(background({ files: [app, file], body }, mode).status, 1, file);
    }
  }
});

const collector = 'Sources/Dashboard/StatsCollector.swift';
const folderInput = (sides, file = collector) => ({ files: [file], contents: { [file]: sides },
  body: record + '\n' + section.replace('BrainBarApp.swift', file) });

test('a Swift file that draws nothing on either side of a UI folder change can take the confirmation', async () => {
  const { needsContent } = await import(CHECKER);
  assert.deepEqual(needsContent([collector, app]), [collector, app]);
  assert.deepEqual(needsContent([collector, ...UI]), []);
  for (const mode of ['--preflight', '--ci']) {
    const result = background(folderInput([MODEL_SOURCE, MODEL_SOURCE + '// old']), mode);
    assert.equal(result.status, 0, result.stdout + result.stderr);
  }
  assert.equal(background({ ...folderInput([MODEL_SOURCE, MODEL_SOURCE]), comments: [] }).status, 1);
});

test('a Swift file in a UI folder that draws on either side, lacks a side or is named View keeps the usual rules', () => {
  const drawing = [SWIFTUI_SOURCE, TOKENS_SOURCE, 'import AppKit\n', '@preconcurrency import QuartzCore\n', 'let row: CGFloat = 8\n',
    'import BrainKit\nlet tint = Color.red\n', 'let title: Font = .body\n', 'let back = MeshGradient(width: 2)\n',
    'let statusColor = 3\n', 'let fade = CABasicAnimation()\n', null];
  for (const mode of ['--preflight', '--ci']) {
    for (const source of drawing) {
      for (const sides of [[source, MODEL_SOURCE], [MODEL_SOURCE, source]]) {
        assert.equal(background(folderInput(sides), mode).status, 1, String(source));
      }
    }
    for (const sides of [undefined, MODEL_SOURCE, [], [MODEL_SOURCE], [MODEL_SOURCE, MODEL_SOURCE, MODEL_SOURCE]]) {
      assert.equal(background(folderInput(sides), mode).status, 1, JSON.stringify(sides));
    }
    assert.equal(background(folderInput([MODEL_SOURCE, MODEL_SOURCE], 'Sources/Dashboard/StatsView.swift'), mode).status, 1);
  }
});

test('the section must visibly name every file and explain the change under a readable record', () => {
  for (const body of [section, record + '\n<!--\n' + section + '\n-->', record + '\n~~~\n' + section + '\n~~~',
    record.replace('codex/', 'unknown/') + '\n' + section, record + '\n```\n' + section + '\n```',
    ...[section.slice(0, -1), section.replace('## ', '### '), section.replace('Only', 'TODO Only'), section.replace('Only', '<reason> Only'),
      section.replace('Only', '[reason] Only'), section.replace('BrainBarApp', 'OtherBrainBarApp'),
      section.replace('Only', '## Tests\nOnly'), '## No visible change\nBrainBarApp.swift.'].map(value => record + '\n' + value)]) {
    assert.equal(background({ body }).status, 1, body);
  }
  const files = [app, 'Other.swift'];
  const contents = Object.fromEntries(files.map(file => [file, 'let window: NSWindow?']));
  assert.equal(background({ files, contents }).status, 1);
  assert.equal(background({ files, contents, body: record + '\n' + section.replace('in BrainBarApp', 'in Other.swift and BrainBarApp') }).status, 0);
  const twins = [app, 'Other/BrainBarApp.swift'];
  const sources = Object.fromEntries(twins.map(file => [file, 'let window: NSWindow?']));
  const ambiguous = section.replace('BrainBarApp.swift', 'BrainBarApp.swift and Other/BrainBarApp.swift');
  assert.equal(background({ files: twins, contents: sources, body: record + '\n' + ambiguous }).status, 1);
  assert.equal(background({ files: twins, contents: sources, body: record + '\n' + section.replace('BrainBarApp.swift', twins.join(' and ')) }).status, 0);
});

test('only CI can defer confirmation for an eligible section', () => {
  const pending = background({ comments: undefined }, '--ci');
  assert.equal(pending.status, 0, pending.stderr);
  assert.match(pending.stdout, /pending the reviewer's confirmation, checked at merge/);
  assert.equal(background({ body: section }, '--ci').status, 1);
  assert.equal(background({ body: record }, '--ci').status, 1);
});

function check(body, files = UI, contents) {
  return spawnSync(process.execPath, [CHECKER, '--json-stdin'], { input: JSON.stringify({ body, files, contents }), encoding: 'utf8' });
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
    '## Design skills\n- `frontend-design:frontend-design`: TODO fill in where this shaped Panel.tsx\n' + EMIL + '\n',
    'Loaded frontend-design:frontend-design and emil-design-eng for the panel layout and the button states.\n',
  ];
  for (const body of empties) {
    const result = check(body);
    assert.equal(result.status, 1, body);
    assert.match(result.stderr, /UI skills missing:/);
  }
});

test('review r1 P2-3: boilerplate, unfilled plain-language templates and non-use lines fail', () => {
  const generic = [
    'Used this skill to shape a choice.',
    'Describe where this skill shaped a choice.',
    '[where this skill shaped a concrete choice]',
    'I did not load either skill today.',
    'one two three four five six',
    'Applied the skill carefully across the whole change set.',
    'The skill was not used for this change at all, Panel.tsx only.',
  ];
  for (const where of generic) {
    for (const body of [`## Design skills\n- frontend-design: ${where}\n${EMIL}\n`, `## Design skills\n${FRONTEND}\n- emil-design-eng: ${where}\n`]) {
      const result = check(body);
      assert.equal(result.status, 1, `${where} :: ${result.stdout}`);
      assert.match(result.stderr, /UI skills missing: the (?:frontend-design:frontend-design|emil-design-eng) bullet/);
    }
  }
});

test('a where sentence passes with a changed UI file or a concrete value as its reference', () => {
  const cases = [
    'kept the hero spacing at 24px with a 1.25 type ratio across breakpoints.',
    'chose a cubic-bezier(0.2, 0, 0, 1) curve for the drawer slide on open.',
    'moved the accent colour to #1a73e8 so links pass contrast in dark mode.',
    'reworked site/components/Panel.tsx so its header no longer wraps on phones.',
    'decided not to animate the Panel toggle at all, keeping it instant for keyboard users.',
  ];
  for (const where of cases) {
    const body = `## Design skills\n- frontend-design: ${where}\n- emil-design-eng: ${where}\n`;
    assert.equal(check(body).status, 0, where);
  }
  // A capitalised component stem counts without its extension; a lower-case stem needs the extension.
  const files = ['brain-bar/Sources/BrainBar/BrainBarSettingsView.swift', 'app/page.tsx'];
  const stem = '## Design skills\n- frontend-design: grouped the BrainBarSettingsView rows by task instead of by source.\n' +
    '- emil-design-eng: gave the BrainBarSettingsView toggles an instant state change with no easing.\n';
  assert.equal(check(stem, files).status, 0);
  const lower = '## Design skills\n- frontend-design: tightened the page header and the hero copy for the launch.\n' +
    '- emil-design-eng: tightened the page header and the hero copy for the launch.\n';
  assert.equal(check(lower, ['app/page.tsx']).status, 1);
});

test('both skills with where sentences pass', () => {
  const result = check(BOTH);
  assert.equal(result.status, 0, result.stderr);
  assert.match(result.stdout, /both design skills named/);
  assert.match(result.stdout, /a reviewer still judges/);
});

test('accepted shape variants: no backticks, dash separator, * bullets, Codex frontend-design route', () => {
  const body = '## Design skills\n* frontend-design — set the Panel.tsx type scale to 14/20 px and the desktop layout.\n' +
    '- emil-design-eng - shaped the copy button press state with a 150ms ease-out exit.\n';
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
  const { classifyPath } = await import(CHECKER);
  const ui = ['src/App.tsx', 'x/Button.jsx', 'a/b.vue', 'a/b.svelte', 'styles/main.css', 'a/theme.scss', 'docs/index.html',
    'brain-bar/Sources/BrainBar/BrainBarSettingsView.swift', 'brain-bar/Sources/BrainBar/BrainBarDriveAuthViews.swift',
    'flow-bar/Sources/VoiceBarUI/AudioLevelMonitor.swift', 'audio-dashboard/app/src/main.ts', 'site/app/page.ts',
    'src/dashboard/server-view.ts', 'packages/x/components/icon.svg', 'web/routes.ts', 'brain-bar/Sources/BrainBar/Views/Components/Dot.swift',
    // review r1 P2-2: MDX pages, styling config, stories and the Storybook preview.
    'src/pages/index.mdx', 'site/app/docs/intro.mdx', 'tailwind.config.ts', 'apps/web/tailwind.config.cjs', 'postcss.config.mjs',
    'src/Button.stories.tsx', '.storybook/preview.ts', '.storybook/main.js'];
  const notUi = ['bun.lock', 'site/package-lock.json', 'app/yarn.lock', 'pnpm-lock.yaml', 'flow-bar/Package.resolved',
    'site/dist/app.css', 'site/.next/page.html', 'node_modules/x/a.tsx', 'site/components/app.min.css', 'site/app/main.css.map',
    'site/components/Button.test.tsx', 'site/components/__tests__/a.tsx', 'skills/x/evals/fixtures/card.html',
    'skills/x/vendor/agent-html/t.html', 'site/components/README.md', 'scripts/ci/check.mjs',
    'src/types.generated.ts', 'site/app/env.d.ts',
    // Negative controls for P2-2: prose docs and story test data stay out.
    'docs/guide.mdx', 'content/docs/getting-started.mdx', 'CHANGELOG.md', 'src/Button.stories.test.tsx', 'src/stories/fixtures/data.json',
    'flow-bar/Tests/VoiceBarUITests/NotchTabMotionTests.swift', 'brain-bar/Tests/BrainBarTests/RetentionTests.swift'];
  for (const path of ui) assert.equal(classifyPath(path), 'ui', path);
  for (const path of notUi) assert.equal(classifyPath(path), 'not-ui', path);
  // A .swift file that the path rules cannot decide is decided by its source.
  for (const path of ['brain-bar/Sources/BrainBar/BrainBarDriveRetention.swift', 'brain-bar/Sources/BrainBar/DesignTokens.swift',
    'brain-bar/Sources/BrainBar/Store.swift']) assert.equal(classifyPath(path), 'source', path);
});

const PROOF_FILES = ['app/proof/run.ts', 'app/proof/recorder/index.tsx', 'apps/audio/app/proof/page.html'];

test('proof tooling paths are non-UI', async () => {
  const { classifyPath } = await import(CHECKER);
  for (const file of PROOF_FILES) assert.equal(classifyPath(file), 'not-ui', file);
});

test('a proof-only diff passes without design skills', async () => {
  const { decide } = await import(CHECKER);
  const result = decide({ body: '', files: PROOF_FILES });
  assert.equal(result.ui, false);
  assert.equal(result.ok, true);
  assert.deepEqual(result.uiFiles, []);
});

test('a mixed proof and viewer diff counts only the viewer as UI', async () => {
  const { decide } = await import(CHECKER);
  const viewer = 'app/viewer/Player.tsx';
  const result = decide({ body: '', files: [...PROOF_FILES, viewer] });
  assert.deepEqual(result.uiFiles, [viewer]);
  assert.equal(result.ui, true);
  assert.equal(result.ok, false);
});

test('review r1 P1: a SwiftUI view not named *View.swift is a UI file; an empty body fails', () => {
  const path = 'brain-bar/Sources/BrainBar/BrainBarDriveRetention.swift';
  const result = check('Adds retention.', [path], { [path]: SWIFTUI_SOURCE });
  assert.equal(result.status, 1);
  assert.match(result.stderr, /BrainBarDriveRetention\.swift/);
  const tokens = 'brain-bar/Sources/BrainBar/DesignTokens.swift';
  assert.equal(check('', [tokens], { [tokens]: TOKENS_SOURCE }).status, 1);
  const model = 'brain-bar/Sources/BrainBar/DriveRetentionPolicy.swift';
  assert.equal(check('', [model], { [model]: MODEL_SOURCE }).status, 0);
  // No source supplied for an undecided Swift file is bad input, never a silent pass.
  assert.equal(check('', [path]).status, 2);
  const listed = spawnSync(process.execPath, [CHECKER, '--needs-content'],
    { input: JSON.stringify({ files: [path, 'site/components/Panel.tsx', 'scripts/a.mjs'] }), encoding: 'utf8' });
  assert.equal(listed.status, 0);
  assert.deepEqual(JSON.parse(listed.stdout), [{ path, sides: ['head', 'base'] }]);
});

test('review r2: a modified Swift file is decided by both sides; losing its last view is a UI change', async () => {
  const path = 'brain-bar/Sources/BrainBar/BrainBarDriveRetention.swift';
  // Head lost the view, base had it: UI on either side makes it a UI file.
  assert.equal(check('', [path], { [path]: [MODEL_SOURCE, SWIFTUI_SOURCE] }).status, 1);
  assert.equal(check('', [path], { [path]: [MODEL_SOURCE, MODEL_SOURCE] }).status, 0);
  assert.equal(check('', [path], { [path]: [] }).status, 2);
  const old = 'brain-bar/Sources/BrainBar/OldRetention.swift';
  const rows = [{ filename: path, status: 'modified' }, { filename: 'a/Added.swift', status: 'added' },
    { filename: 'a/Gone.swift', status: 'removed' }, { filename: 'a/New.swift', previous_filename: old, status: 'renamed' }];
  const listed = spawnSync(process.execPath, [CHECKER, '--needs-content'],
    { input: JSON.stringify({ files: [path, 'a/Added.swift', 'a/Gone.swift', 'a/New.swift', old], rows }), encoding: 'utf8' });
  assert.equal(listed.status, 0, listed.stderr);
  assert.deepEqual(JSON.parse(listed.stdout), [
    { path, sides: ['head', 'base'] }, { path: 'a/Added.swift', sides: ['head'] }, { path: 'a/Gone.swift', sides: ['base'] },
    { path: 'a/New.swift', sides: ['head'] }, { path: old, sides: ['base'] }]);
});

test('git mode: base...head diff decides, body from a file; deletions and Swift sources count', () => {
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
    mkdirSync(join(repo, 'brain-bar'), { recursive: true });
    writeFileSync(join(repo, 'site/components/Panel.tsx'), 'export {}\n');
    writeFileSync(join(repo, 'notes.txt'), 'a\n');
    writeFileSync(join(repo, 'brain-bar/Mixed.swift'), SWIFTUI_SOURCE);
    git('add', '.'); git('commit', '-qm', 'base');
    const base = git('rev-parse', 'HEAD');
    // Review r2: a branch where Mixed.swift survives but loses its last view.
    git('checkout', '-q', '-b', 'lost-view');
    writeFileSync(join(repo, 'brain-bar/Mixed.swift'), MODEL_SOURCE);
    git('commit', '-qam', 'drop the view, keep the model');
    const lostHead = git('rev-parse', 'HEAD');
    git('checkout', '-q', '-');
    writeFileSync(join(repo, 'notes.txt'), 'b\n');
    writeFileSync(join(repo, 'brain-bar/Store.swift'), MODEL_SOURCE);
    git('add', '.'); git('commit', '-qm', 'docs and a model');
    const quietHead = git('rev-parse', 'HEAD');
    git('config', 'core.quotePath', 'true');
    writeFileSync(join(repo, 'שלום.tsx'), 'export {}\n');
    git('add', '.'); git('commit', '-qm', 'add a component');
    const unicodeHead = git('rev-parse', 'HEAD');
    git('rm', '-q', 'שלום.tsx');
    writeFileSync(join(repo, 'brain-bar/BrainBarDriveRetention.swift'), SWIFTUI_SOURCE);
    git('add', '.'); git('commit', '-qm', 'swiftui view');
    const swiftHead = git('rev-parse', 'HEAD');
    git('rm', '-q', 'site/components/Panel.tsx'); git('commit', '-qm', 'remove panel');
    const uiHead = git('rev-parse', 'HEAD');
    const empty = join(repo, 'empty.md');
    const both = join(repo, 'both.md');
    writeFileSync(empty, 'no section\n');
    writeFileSync(both, BOTH.replaceAll('Panel.tsx', 'BrainBarDriveRetention.swift'));
    const run = (head, file, from = base) => spawnSync(process.execPath, [CHECKER, '--base', from, '--head', head, '--body-file', file], { cwd: repo, encoding: 'utf8' });
    assert.equal(run(quietHead, empty).status, 0);
    assert.equal(run(unicodeHead, empty).status, 1);
    assert.equal(run(lostHead, empty).status, 1, run(lostHead, empty).stdout);
    assert.equal(run(swiftHead, empty).status, 1);
    assert.equal(run(uiHead, empty).status, 1);
    const deletion = run(uiHead, empty, swiftHead);
    assert.equal(deletion.status, 1);
    assert.match(deletion.stderr, /missing a "## Design skills" section/);
    assert.equal(run(uiHead, both).status, 0, run(uiHead, both).stderr);
  } finally {
    rmSync(repo, { recursive: true, force: true });
  }
});

// A stand-in `gh` on PATH: serves a PR view, its file rows and file sources from a JSON spec.
function prMode(spec) {
  const dir = mkdtempSync(join(tmpdir(), 'ui-skills-gh-'));
  try {
    writeFileSync(join(dir, 'spec.json'), JSON.stringify(spec));
    // Never process.exit() after writing: on Linux a piped stdout is flushed asynchronously and
    // exit() drops the tail (CI saw 681 of 3001 rows). Set exitCode and let the process drain.
    writeFileSync(join(dir, 'gh'), `#!${process.execPath}
const spec = JSON.parse(require('fs').readFileSync(${JSON.stringify(join(dir, 'spec.json'))}, 'utf8'));
const args = process.argv.slice(2);
const endpoint = args.find(a => a.startsWith('repos/')) ?? '';
if (args[0] === 'pr') {
  process.stdout.write(JSON.stringify(spec.view));
} else if (endpoint.includes('/pulls/')) {
  process.stdout.write(spec.rows.map(row => JSON.stringify(row) + '\\n').join(''));
} else {
  const [rawPath, ref] = endpoint.split('/contents/')[1].split('?ref=');
  const source = spec.sources[decodeURIComponent(rawPath)];
  const text = source !== null && typeof source === 'object' ? source[ref] : source; // {ref: text} per side
  if (typeof text === 'string') {
    process.stdout.write(JSON.stringify({ encoding: 'base64', content: Buffer.from(text).toString('base64') }));
  } else {
    process.stderr.write('Not Found\\n');
    process.exitCode = 1;
  }
}
`);
    chmodSync(join(dir, 'gh'), 0o755);
    return spawnSync(process.execPath, [CHECKER, '--repo', 'owner/repo', '--pr', '1', '--head', 'a'.repeat(40)],
      { env: { PATH: dir + delimiter + process.env.PATH }, encoding: 'utf8' });
  } finally {
    rmSync(dir, { recursive: true, force: true });
  }
}

test('review r1 P2-4: PR mode counts current names only, needs a valid count, fails closed at the cap', () => {
  const view = { headRefOid: 'a'.repeat(40), baseRefOid: 'b'.repeat(40), body: '', changedFiles: 3001 };
  const rows = Array.from({ length: 3000 }, (_, i) => ({ filename: `src/file${i}.py`, status: 'modified' }));
  rows[0] = { filename: 'src/file0.py', previous_filename: 'src/old-name.py', status: 'renamed' };
  const capped = prMode({ view, rows, sources: {} });
  assert.equal(capped.status, 2, capped.stdout);
  assert.match(capped.stderr, /file list incomplete \(3000 of 3001; GitHub lists at most 3000\)/);
  for (const changedFiles of [undefined, -1, '3', 2.5]) {
    const result = prMode({ view: { ...view, changedFiles }, rows: rows.slice(0, 3), sources: {} });
    assert.equal(result.status, 2, String(changedFiles));
    assert.match(result.stderr, /changedFiles count missing or invalid/);
  }
  const complete = prMode({ view: { ...view, changedFiles: 3 }, rows: rows.slice(0, 3), sources: {} });
  assert.equal(complete.status, 0, complete.stderr);
});

test('PR mode accepts full design notes when a JSON side cannot be read', () => {
  const view = { headRefOid: head, baseRefOid: 'b'.repeat(40), body: BOTH, changedFiles: 1 };
  for (const filename of [pkg, 'site/data/catalog.json']) {
    const rows = [{ filename, status: 'modified' }];
    const sources = { [filename]: { [head]: '[]' } };
    const result = prMode({ view, rows, sources });
    assert.equal(result.status, 0, result.stderr);
    const missing = prMode({ view: { ...view, body: '' }, rows, sources });
    assert.equal(missing.status, 1, missing.stderr);
    assert.doesNotMatch(missing.stderr, /confirmed head=/);
  }
});

test('PR mode reads an undecided Swift file at head, a deleted one at base', () => {
  const view = { headRefOid: 'a'.repeat(40), baseRefOid: 'b'.repeat(40), body: '', changedFiles: 1 };
  const path = 'brain-bar/Sources/BrainBar/BrainBarMaintenanceRetry.swift';
  const ui = prMode({ view, rows: [{ filename: path, status: 'modified' }], sources: { [path]: SWIFTUI_SOURCE } });
  assert.equal(ui.status, 1, ui.stderr);
  const quiet = prMode({ view, rows: [{ filename: path, status: 'modified' }], sources: { [path]: MODEL_SOURCE } });
  assert.equal(quiet.status, 0, quiet.stderr);
  const unreadable = prMode({ view, rows: [{ filename: path, status: 'modified' }], sources: {} });
  assert.equal(unreadable.status, 2);
  // Review r2: the head side lost the view, the base side had it.
  const lost = prMode({ view, rows: [{ filename: path, status: 'modified' }],
    sources: { [path]: { [view.headRefOid]: MODEL_SOURCE, [view.baseRefOid]: SWIFTUI_SOURCE } } });
  assert.equal(lost.status, 1, lost.stderr);
  const baseMissing = prMode({ view, rows: [{ filename: path, status: 'modified' }],
    sources: { [path]: { [view.headRefOid]: MODEL_SOURCE } } });
  assert.equal(baseMissing.status, 2);
  assert.match(baseMissing.stderr, /base source/);
  const added = prMode({ view, rows: [{ filename: path, status: 'added' }], sources: { [path]: { [view.headRefOid]: MODEL_SOURCE } } });
  assert.equal(added.status, 0, added.stderr);
});

test('bad input exits 2, never 0', () => {
  assert.equal(spawnSync(process.execPath, [CHECKER], { encoding: 'utf8' }).status, 2);
  assert.equal(spawnSync(process.execPath, [CHECKER, '--json-stdin'], { input: 'not json', encoding: 'utf8' }).status, 2);
  assert.equal(spawnSync(process.execPath, [CHECKER, '--json-stdin'], { input: '{"body":"","files":"a.tsx"}', encoding: 'utf8' }).status, 2);
});
