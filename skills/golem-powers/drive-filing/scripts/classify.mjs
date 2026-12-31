#!/usr/bin/env node
// Synchronous compatibility API; whole-folder work runs in a bounded async pool.
import { readFileSync } from 'node:fs';
import { spawnSync } from 'node:child_process';
import { resolve } from 'node:path';
import { fileURLToPath } from 'node:url';
import { startedDirectly } from './started-directly.mjs';

export function classify(root, options = {}) {
  if (options.budgetMs !== undefined && (!Number.isFinite(options.budgetMs) || options.budgetMs <= 0 || options.budgetMs > 86_400_000)) throw new Error('invalid-budget');
  if (options.workers !== undefined && (!Number.isInteger(options.workers) || options.workers < 1 || options.workers > 32)) throw new Error('invalid-workers');
  const child = spawnSync(process.execPath, [fileURLToPath(new URL('./classify-engine.mjs',import.meta.url)), JSON.stringify({root,options})],
    {encoding:'utf8',maxBuffer:256*1024*1024});
  if (child.error || child.status !== 0) throw new Error('scan-classification-error');
  return JSON.parse(child.stdout);
}
export function verifyReports(reports) {
  if (!Array.isArray(reports) || !reports.length) return false;
  return reports.every(saved => saved.status === 'CLEAR' && saved.files === saved.members?.length &&
    saved.members.every(m => /^[a-f0-9]{64}$/.test(m.sha256) && Number.isSafeInteger(m.bytes)) &&
    (() => { const current = classify(saved.root, {verify:true}); return current.status === 'CLEAR' &&
      JSON.stringify(current.members) === JSON.stringify(saved.members); })());
}
if (startedDirectly(import.meta.url)) {
  try {
    if (process.argv[2] === '--verify') {
      if (process.argv.length !== 4 || !verifyReports(JSON.parse(readFileSync(process.argv[3],'utf8')))) throw new Error();
      console.log('scan-receipt-verified');
    } else {
      const roots=[], options={};
      for(let i=2;i<process.argv.length;i++) {
        const arg=process.argv[i];
        if(arg==='--receipt-dir') options.receiptDir=resolve(process.argv[++i]);
        else if(arg==='--budget-ms') options.budgetMs=Number(process.argv[++i]);
        else if(arg==='--workers') options.workers=Number(process.argv[++i]);
        else if(arg.startsWith('--')) throw new Error();
        else roots.push(arg);
      }
      if(!roots.length || (options.receiptDir && roots.length!==1)) throw new Error();
      const reports=roots.map(root=>classify(root,options));
      console.log(JSON.stringify(reports,null,2));
      if(reports.some(report=>!report.files)) { console.error('scan-no-files'); process.exitCode=1; }
    }
  } catch { console.error(process.argv[2]==='--verify'?'scan-receipt-mismatch':'scan-classification-error'); process.exitCode=1; }
}
