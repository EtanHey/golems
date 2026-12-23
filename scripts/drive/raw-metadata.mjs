import { readDriveMetadata } from './verify-ledger.mjs';

try {
  if (process.argv.length !== 3) throw Error();
  process.stdout.write(await readDriveMetadata(process.argv[2]));
} catch {
  process.exitCode = 1;
}
