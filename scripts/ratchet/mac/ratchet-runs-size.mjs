#!/usr/bin/env node
import fs from 'node:fs';
import path from 'node:path';
import { defaultRoot, inspectTree } from '../prune-runs.mjs';
const ceiling = Number(process.env.GOLEMS_RATCHET_RUNS_MAX_GB ?? 10);
if (!Number.isFinite(ceiling) || ceiling <= 0) throw new Error('invalid size ceiling');
const root = defaultRoot();
const bytes = fs.existsSync(root) ? inspectTree(root, { allowSymlinks: true }).bytes : 0;
const health = bytes <= ceiling * 1e9;
// The JSON lands in a public PR comment: print the root relative to the main checkout, never a home folder.
const shown = path.relative(path.resolve(root, '../..'), root).split(path.sep).join('/');
console.log(JSON.stringify({ root: shown, bytes, size_gb: bytes / 1e9, ceiling_gb: ceiling, health }));
process.exitCode = health ? 0 : 1;
