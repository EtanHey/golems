import assert from 'node:assert/strict';
import { existsSync } from 'node:fs';
import test from 'node:test';
test('production API launcher is retired', () => {
  assert.equal(existsSync(new URL('../scripts/verify-section.mjs', import.meta.url)), false);
});
