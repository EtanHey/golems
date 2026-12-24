import { readDriveMetadata } from './verify-ledger.mjs';

try {
  if (process.argv.length !== 3) throw Error();
  process.stdout.write(await readDriveMetadata(process.argv[2]));
} catch (error) {
  // guarded-remove reads the exit code: 3 is no usable Drive sign-in here. The error itself is never printed.
  process.exitCode = error?.message === 'Drive authentication unavailable' ? 3 : 1;
}
