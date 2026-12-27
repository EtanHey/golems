// One Node process per test, a fresh JS environment for every real CLI invocation.
import { once } from 'node:events';
import fs from 'node:fs';
import { syncBuiltinESMExports } from 'node:module';
import { createInterface } from 'node:readline';
import { isMainThread, Worker, workerData } from 'node:worker_threads';

if (!isMainThread) {
  // Workers share fd 0 with the parent. Supply this request's stdin before
  // the entry module imports readFileSync, leaving ordinary file reads alone.
  const read = fs.readFileSync;
  fs.readFileSync = (file, ...args) => file === 0 ? workerData : read(file, ...args);
  syncBuiltinESMExports();
} else {
  for await (const line of createInterface({ input: process.stdin })) {
    const [file, argv, input] = JSON.parse(line);
    const worker = new Worker(file, {
      argv, workerData: input, execArgv: ['--import', import.meta.url], stdout: true, stderr: true,
    });
    let stdout = '', stderr = '';
    worker.stdout.setEncoding('utf8').on('data', chunk => { stdout += chunk; });
    worker.stderr.setEncoding('utf8').on('data', chunk => { stderr += chunk; });
    const [code] = await once(worker, 'exit');
    console.log(JSON.stringify([code, stdout, stderr]));
  }
}
