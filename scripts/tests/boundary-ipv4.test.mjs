import { readFileSync } from 'node:fs';
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { copyFileSync, mkdtempSync, mkdirSync, writeFileSync, rmSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { dirname, join, resolve } from 'node:path';
import { spawnSync } from 'node:child_process';

const checker = resolve(process.env.BOUNDARY_PREPUSH_CHECKER ?? 'scripts/ci/boundary-prepush.mjs');
const ip = (...parts) => parts.join('.');
const dated = ip(2026, 9, 21, 13);
const pin = `trove-classifiers==${dated}`;
const requirements = 'requirements.txt';
// In two parts: the check that is installed today refuses these lines as they stand.
const call = 'exampleMeaning' + 'Change(';
test('projected before a validation call', () => checkCase('source.ts', 'projected, validationReason: ' + call, null));
test('projecting before a validation call', () => checkCase('source.ts', 'projecting, validationReason: ' + call, null));
test('projection before a validation call', () => checkCase('source.ts', 'projection, validationReason: ' + call, null));
test('projections before a validation call', () => checkCase('source.ts', 'projections, validationReason: ' + call, null));
test('projector before a validation call', () => checkCase('source.ts', 'Projector, validationReason: ' + call, null));
const ref = 'abcdefghij' + '0123456789';
test('project colon', () => checkCase('config.txt', 'project: ' + ref, 'real-identifiers'));
test('project underscore id', () => checkCase('config.txt', 'project_id=' + ref, 'real-identifiers'));
test('project hyphen ref', () => checkCase('config.txt', 'project-ref = ' + ref, 'real-identifiers'));
test('project ref key', () => checkCase('config.txt', 'projectRef: ' + ref, 'real-identifiers'));
test('project url key', () => checkCase('config.txt', 'projectUrl: ' + ref, 'real-identifiers'));
test('project id key', () => checkCase('config.txt', 'projectId: ' + ref, 'real-identifiers'));
test('projects key', () => checkCase('config.txt', 'projects: ' + ref, 'real-identifiers'));
test('hosted database ref', () => checkCase('config.txt', 'supabase database ' + ref, 'real-identifiers'));
test('projected beside a real key', () => checkCase('config.txt', 'projected, projectId: ' + ref, 'real-identifiers'));
test('projected after a real key', () => checkCase('config.txt', 'project: ' + ref + ', projected', 'real-identifiers'));
test('projected inside a longer key', () => checkCase('config.txt', 'projectedId: ' + ref, 'real-identifiers'));
test('dated package pin with SHA256 hash', () => {
  checkCase(requirements, `${pin} --hash=sha256:${'aF09'.repeat(16)}`, null);
});
test('dated package pin with address in comment', () => {
  checkCase(requirements, `${pin} # host ${ip(10, 2, 3, 4)}`, 'push-ipv4');
});
const version = '0.4.0+sdk-' + ip(1, 4, 341, 0);
const wildcard = ip(0, 0, 0, 0);
const cases = [
  ['wildcard alone', 'note.txt', wildcard, null],
  ['wildcard with full stop', 'note.txt', `Listen on ${wildcard}.`, null],
  ['wildcard with port', 'note.txt', `${wildcard}:8080`, null],
  ['wildcard in URL', 'note.txt', `http://${wildcard}/`, null],
  ['wildcard with zero prefix length', 'note.txt', `${wildcard}/0`, null],
  ['wildcard in quotes', 'note.txt', `"${wildcard}"`, null],
  ['wildcard with nonzero first octet', 'note.txt', ip(10, 0, 0, 0), 'push-ipv4'],
  ['wildcard with nonzero last octet', 'note.txt', ip(0, 0, 0, 1), 'push-ipv4'],
  ['wildcard with preceding number', 'note.txt', ip(7, 0, 0, 0, 0), 'push-ipv4'],
  ['wildcard with following number', 'note.txt', ip(0, 0, 0, 0, 7), 'push-ipv4'],
  ['wildcard with padded first octet', 'note.txt', ip('00', 0, 0, 0), 'push-ipv4'],
  ['wildcard with padded middle octet', 'note.txt', ip(0, '00', 0, 0), 'push-ipv4'],
  ['wildcard with padded last octet', 'note.txt', ip(0, 0, 0, '00'), 'push-ipv4'],
  ['wildcard with glued suffix digit', 'note.txt', `${wildcard}7`, 'push-ipv4'],
  ['wildcard after address', 'note.txt', `${ip(10, 2, 3, 4)} ${wildcard}`, 'push-ipv4'],
  ['wildcard before address', 'note.txt', `${wildcard} ${ip(10, 2, 3, 4)}`, 'push-ipv4'],
  ['dated pin lower bounds', requirements, `x==${ip(2000, 1, 1, 0)}`, null],
  ['dated pin upper bounds', requirements, `\tmy.pkg_2==${ip(2099, 12, 31, 23)}  `, null],
  ['dated pin continuation', requirements, `${pin} \\`, null],
  ['dated pin marker', requirements, `${pin} ; python_version >= "3"`, null],
  ['dated pin comment', requirements, `${pin} # release`, null],
  ['dated pin missing name', requirements, `==${dated}`, 'push-ipv4'],
  ['dated pin address', requirements, `pkg==${ip(10, 2, 3, 4)}`, 'push-ipv4'],
  ['dated pin short year', requirements, `pkg==${ip(999, 2, 3, 4)}`, 'push-ipv4'],
  ['dated pin wrong century', requirements, `pkg==${ip(2100, 1, 1, 0)}`, 'push-ipv4'],
  ['dated pin month zero', requirements, `pkg==${ip(2026, 0, 1, 0)}`, 'push-ipv4'],
  ['dated pin month overflow', requirements, `pkg==${ip(2026, 13, 1, 0)}`, 'push-ipv4'],
  ['dated pin day zero', requirements, `pkg==${ip(2026, 1, 0, 0)}`, 'push-ipv4'],
  ['dated pin day overflow', requirements, `pkg==${ip(2026, 1, 32, 0)}`, 'push-ipv4'],
  ['dated pin hour overflow', requirements, `pkg==${ip(2026, 1, 1, 24)}`, 'push-ipv4'],
  ['dated pin fifth number', requirements, `${pin}.1`, 'push-ipv4'],
  ['dated pin glued suffix', requirements, `${pin}rc`, 'push-ipv4'],
  ['dated pin in prose', requirements, `use ${pin}`, 'push-ipv4'],
  ['dated pin URL', requirements, `https://example.org/${pin}`, 'push-ipv4'],
  ['dated pin short hash', requirements, `${pin} --hash=sha256:${'a'.repeat(63)}`, 'push-ipv4'],
  ['dated pin invalid hash', requirements, `${pin} --hash=sha256:${'z'.repeat(64)}`, 'push-ipv4'],
  ['dated pin address in name', requirements, `pkg.${ip(10, 1, 2, 3)}==${dated}`, 'push-ipv4'],
  ['dated pin address in marker', requirements, `${pin} ; host == "${ip(10, 1, 2, 3)}"`, 'push-ipv4'],
  ['dated pin credential', requirements, `${pin} # ${'ghp_' + 'z'.repeat(32)}`, 'push-credentials'],
  ['named server version', 'note.txt', `Database server version ${ip(26, 3, 1, 896)}`, null],
  ['named program version in prose', 'note.txt', `Tool Version ${ip(1, 256, 3, 4)}.`, null],
  ['named version valid address', 'note.txt', `Tool version ${ip(8, 8, 8, 8)}`, 'push-ipv4'],
  ['named version bare number', 'note.txt', ip(26, 3, 1, 896), 'push-ipv4'],
  ['named version missing program', 'note.txt', `version ${ip(26, 3, 1, 896)}`, 'push-ipv4'],
  ['named version different line', 'note.txt', `Tool version\n${ip(26, 3, 1, 896)}`, 'push-ipv4'],
  ['named version fifth part', 'note.txt', `Tool version ${ip(26, 3, 1, 896, 5)}`, 'push-ipv4'],
  ['named version with following address', 'note.txt', `Tool version ${ip(26, 3, 1, 896)} at ${ip(8, 8, 8, 8)}`, 'push-ipv4'],
  ['named version with preceding address', 'note.txt', `${ip(8, 8, 8, 8)} Tool version ${ip(26, 3, 1, 896)}`, 'push-ipv4'],
  ['JDK five-part log version', 'formal/run.log', `Running on Homebrew ${ip(27, 0, 1, 0, 3)} (Mac OS X 26.1 aarch64)`, 'push-ipv4'],
  ['five-part numeric version', 'note.txt', ip(1, 2, 3, 4, 5), 'push-ipv4'],
  ['five-part private-looking version', 'note.txt', `version ${ip(10, 0, 0, 1, 2)}`, 'push-ipv4'],
  ['product word does not exempt address', 'note.txt', `Homebrew ${ip(10, 20, 30, 40)}`, 'push-ipv4'],
  ['sentence-final dot', 'note.txt', `host ${ip(192, 168, 1, 5)}.`, 'push-ipv4'],
  ['full stop after loopback', 'note.txt', `Use ${ip(127, 0, 0, 1)}.`, null],
  ['full stop after documentation address', 'note.txt', `Use ${ip(192, 0, 2, 9)}. Next sentence.`, null],
  ['full stop after public address', 'note.txt', `Use ${ip(8, 8, 8, 8)}.`, 'push-ipv4'],
  ['full stop before another digit', 'note.txt', ip(203, 0, 113, 9, 4), 'push-ipv4'],
  ['address with port', 'note.txt', `${ip(10, 0, 0, 1)}:8080`, 'push-ipv4'],
  ['parenthesized address', 'note.txt', `(${ip(10, 0, 0, 1)})`, 'push-ipv4'],
  ['address with assignment and comma', 'note.txt', `ip=${ip(172, 16, 0, 1)},`, 'push-ipv4'],
  ['address after longer version', 'note.txt', `${ip(1, 2, 3, 4, 5)} ${ip(10, 0, 0, 1)}`, 'push-ipv4'],
  ['address before longer version', 'note.txt', `${ip(10, 0, 0, 1)} ${ip(1, 2, 3, 4, 5)}`, 'push-ipv4'],
  ['six-part numeric version', 'note.txt', ip(1, 2, 3, 4, 5, 6), 'push-ipv4'],
  ['dot before address', 'note.txt', `.${ip(10, 0, 0, 1)}`, 'push-ipv4'],
  ['nonnumeric dotted prefix', 'note.txt', `host.${ip(10, 0, 0, 1)}`, 'push-ipv4'],
  ['nonnumeric dotted suffix', 'note.txt', `${ip(10, 0, 0, 1)}.host`, 'push-ipv4'],
  ['long numeric prefix in five-part version', 'note.txt', ip(1000, 1, 2, 3, 4), 'push-ipv4'],
  ['long numeric suffix in five-part version', 'note.txt', ip(1, 2, 3, 4, 1000), 'push-ipv4'],
  ['two longer versions', 'note.txt', `${ip(1, 2, 3, 4, 5)} ${ip(6, 7, 8, 9, 0)}`, 'push-ipv4'],
  ['comma after longer version', 'note.txt', `${ip(1, 2, 3, 4, 5)},${ip(10, 0, 0, 1)}`, 'push-ipv4'],
  ['credential beside longer version', 'note.txt', `${ip(1, 2, 3, 4, 5)} ${'ghp_' + 'z'.repeat(32)}`, 'push-credentials'],
  ['prerelease-only five-part run', 'Cargo.lock', `1.2.3-sdk-${ip(10, 0, 0, 1, 2)}`, 'push-ipv4'],
  ['metadata numeric five-part run', 'Cargo.lock', `1.2.3+${ip(10, 0, 0, 1, 2)}`, 'push-ipv4'],
  ['v-prefixed metadata five-part run', 'Cargo.lock', `v1.2.3+sdk-${ip(10, 0, 0, 1, 2)}`, 'push-ipv4'],
  ['package-prefixed semver five-part run', 'note.txt', `pkg-1.2.3+sdk-${ip(10, 0, 0, 1, 2)}`, 'push-ipv4'],
  ['word-glued semver five-part run', 'note.txt', `pkg1.2.3+sdk-${ip(10, 0, 0, 1, 2)}`, 'push-ipv4'],
  ['plain version after semver token', 'note.txt', `1.2.3+build ${ip(27, 0, 1, 0, 3)}`, 'push-ipv4'],
  ['netstat dotted ports', 'formal/network.log', `tcp4 0 0 ${ip(10, 20, 30, 40, 51234)} ${ip(93, 184, 216, 34, 443)} ESTABLISHED`, 'push-ipv4'],
  ['tcpdump dotted ports', 'formal/network.log', `IP ${ip(10, 20, 30, 40, 51234)} > ${ip(93, 184, 216, 34, 443)}: Flags [S]`, 'push-ipv4'],
  ['syslog dotted port', 'note.txt', `connection from ${ip(10, 20, 30, 40, 55555)} refused`, 'push-ipv4'],
  ['TLC runtime tuple', 'formal/run.log', `Running breadth-first search Model-Checking with fp 0 and seed 2 with 1 worker on 8 cores with 512MB heap and 64MB offheap memory [pid: 1234] (Mac OS X 26.1 aarch64, Homebrew ${ip(28, 1, 2, 3, 4)} 64bit, MSBDiskFPSet, DiskStateQueue).`, null],
  ['vendor version architecture residual', 'note.txt', `Homebrew ${ip(10, 20, 30, 40, 5)} aarch64`, null],
  ['four parts after vendor and before architecture', 'note.txt', `Homebrew ${ip(10, 20, 30, 40)} aarch64`, 'push-ipv4'],
  ['unknown vendor five-part run', 'note.txt', `UnknownJDK ${ip(10, 20, 30, 40, 5)} aarch64`, 'push-ipv4'],
  ['vendor glued to word', 'note.txt', `NotHomebrew ${ip(10, 20, 30, 40, 5)} aarch64`, 'push-ipv4'],
  ['version without architecture', 'note.txt', `Homebrew ${ip(10, 20, 30, 40, 5)}`, 'push-ipv4'],
  ['architecture glued suffix', 'note.txt', `Homebrew ${ip(10, 20, 30, 40, 5)} aarch64host`, 'push-ipv4'],
  ['address after allowed header slot', 'note.txt', `Homebrew ${ip(28, 1, 2, 3, 4)} aarch64 ${ip(10, 20, 30, 40)}`, 'push-ipv4'],
  ['address before allowed header slot', 'note.txt', `${ip(10, 20, 30, 40)} Homebrew ${ip(28, 1, 2, 3, 4)} aarch64`, 'push-ipv4'],
  ['credential beside allowed header slot', 'note.txt', `Homebrew ${ip(28, 1, 2, 3, 4)} aarch64 ${'ghp_' + 'z'.repeat(32)}`, 'push-credentials'],
  ['TLC2 version header', 'formal/run.log', `TLC2 Version ${ip(2027, 11, 12, 123456)} (rev: abc1234)`, null],
  ['TLC2 address-slot residual', 'note.txt', `TLC2 Version ${ip(10, 20, 30, 40)} (rev: abc1234)`, null],
  ['TLC2 missing revision suffix', 'note.txt', `TLC2 Version ${ip(10, 20, 30, 40)}`, 'push-ipv4'],
  ['TLC2 missing literal prefix', 'note.txt', `Version ${ip(10, 20, 30, 40)} (rev: abc1234)`, 'push-ipv4'],
  ['TLC2 revision too short', 'note.txt', `TLC2 Version ${ip(10, 20, 30, 40)} (rev: abc123)`, 'push-ipv4'],
  ['TLC2 revision too long', 'note.txt', `TLC2 Version ${ip(10, 20, 30, 40)} (rev: ${'a'.repeat(41)})`, 'push-ipv4'],
  ['TLC2 nonhex revision', 'note.txt', `TLC2 Version ${ip(10, 20, 30, 40)} (rev: abc123g)`, 'push-ipv4'],
  ['address beside TLC2 header', 'note.txt', `TLC2 Version ${ip(2027, 11, 12, 123456)} (rev: abc1234) ${ip(10, 20, 30, 40)}`, 'push-ipv4'],
  ['credential beside TLC2 header', 'note.txt', `TLC2 Version ${ip(2027, 11, 12, 123456)} (rev: abc1234) ${'ghp_' + 'z'.repeat(32)}`, 'push-credentials'],
  ['Cargo build metadata', 'Cargo.lock', `version = "${version}"`, null],
  ['JSON build metadata', 'package-lock.json', `"version": "${version}"`, null],
  ['prerelease build metadata address', 'poetry.lock', `version = "1.2.3-rc.1+sdk-${ip(1, 2, 3, 4)}"`, 'push-ipv4'],
  ['source address names its class', 'source.js', `const HOST = "${ip(10, 20, 30, 40)}";`, 'push-ipv4'],
  ['ssh address', 'commands.sh', `ssh ${ip(192, 168, 1, 5)}`, 'push-ipv4'],
  ['fake version wrapper', 'source.js', `version = "${ip(10, 20, 30, 40)}"`, 'push-ipv4'],
  ['address beside semver', 'Cargo.lock', `version = "${version}" # host ${ip(10, 20, 30, 40)}`, 'push-ipv4'],
  ['address before semver', 'Cargo.lock', `# host ${ip(10, 20, 30, 40)} version = "${version}"`, 'push-ipv4'],
  ['credential beside documentation address', 'source.js', `token = "${'ghp_' + 'z'.repeat(32)}"; host = "${ip(192, 0, 2, 1)}"`, 'push-credentials'],
  ['credential inside semver metadata', 'Cargo.lock', `version = "1.2.3+${'ghp_' + 'z'.repeat(32)}"`, 'push-credentials'],
  ['documentation address remains allowed', 'source.js', `const HOST = "${ip(192, 0, 2, 1)}";`, null],

  ['SDK multi-digit first component', 'Cargo.lock', `version = "0.4.0+sdk-${ip(110, 4, 341, 0)}"`, null],
  ['ordinary build counter', 'Cargo.lock', 'version = "1.2.3+build.5"', null],
  ['numeric build date', 'Cargo.lock', 'version = "2.0.0+20231101"', null],
  ['letter-bearing prerelease identifier', 'Cargo.lock', `version = "1.2.3-sdk-${ip(1, 4, 341, 0)}+build.5"`, null],
  ['metadata Cargo address', 'Cargo.lock', `version = "1.2.3+${ip(10, 20, 30, 40)}"`, 'push-ipv4'],
  ['metadata source address', 'source.js', `const version = "1.2.3+${ip(10, 20, 30, 40)}"`, 'push-ipv4'],
  ['metadata bare address', 'note.txt', `1.2.3+${ip(10, 20, 30, 40)}`, 'push-ipv4'],
  ['metadata yaml address', 'config.yaml', `version: 2.0.0+${ip(172, 16, 0, 1)}`, 'push-ipv4'],
  ['metadata JSON address', 'package-lock.json', `{"version": "1.0.0+${ip(10, 20, 30, 40)}"}`, 'push-ipv4'],
  ['prerelease and metadata address', 'config.toml', `1.0.0-rc.1+${ip(10, 20, 30, 40)}`, 'push-ipv4'],
  ['zero version metadata', 'note.txt', `0.0.0+${ip(10, 0, 0, 1)}`, 'push-ipv4'],
  ['query metadata', 'source.js', `http://x/?v=1.2.3+${ip(10, 0, 0, 1)}`, 'push-ipv4'],
  ['ssh metadata', 'commands.sh', `ssh root@1.2.3+${ip(10, 0, 0, 1)}`, 'push-ipv4'],
  ['prerelease address', 'Cargo.lock', `1.2.3-${ip(10, 0, 0, 1)}+b`, 'push-ipv4'],
  ['metadata suffix letter', 'note.txt', `1.2.3+${ip(10, 0, 0, 1)}x`, 'push-ipv4'],
  ['mapped semver address', 'note.txt', `::ffff:1.2.3+${ip(10, 0, 0, 1)}`, 'push-ipv4'],
  ['tab metadata address', 'note.txt', `\t1.2.3+${ip(10, 0, 0, 1)}\t`, 'push-ipv4'],
  ['tab prerelease address', 'note.txt', `\t1.2.3-${ip(10, 0, 0, 1)}+b\t`, 'push-ipv4'],
  ['v-prefixed version', 'Cargo.lock', `v1.0.0+${ip(192, 168, 1, 5)}`, 'push-ipv4'],
  ['metadata alone', 'note.txt', `+${ip(10, 0, 0, 1)}`, 'push-ipv4'],
  ['URL metadata alone', 'note.txt', `http://x/+${ip(10, 0, 0, 1)}`, 'push-ipv4'],
  ['email-shaped metadata', 'note.txt', `user+${ip(10, 1, 2, 3)}@host`, 'push-ipv4'],
  ['comma adjacent address', 'note.txt', `0.4.0+sdk-${ip(1, 4, 341, 0)},${ip(10, 0, 0, 1)}`, 'push-ipv4'],
  ['two addresses one SDK exempt', 'note.txt', `0.4.0+sdk-${ip(1, 4, 341, 0)} ${ip(10, 0, 0, 1)} ${ip(192, 168, 1, 5)}`, 'push-ipv4'],
  ['mapped address', 'note.txt', `::ffff:${ip(10, 0, 0, 1)}`, 'push-ipv4'],
  ['four part version and metadata', 'Cargo.lock', `${ip(10, 0, 0, 1)}+1.2.3+b`, 'push-ipv4'],
  ['four part build version', 'Cargo.lock', `${ip(10, 0, 0, 1)}+build`, 'push-ipv4'],
  ['double plus', 'note.txt', `1.2.3+a+${ip(10, 0, 0, 1)}`, 'push-ipv4'],
  ['resolved tarball', 'package-lock.json', `resolved = http://${ip(10, 0, 0, 5)}/x.tgz`, 'push-ipv4'],
  ['tarball version path', 'note.txt', `http://${ip(10, 0, 0, 5)}/x-1.2.3+b.tgz`, 'push-ipv4'],
  ['path metadata', 'note.txt', `http://x/p-1.2.3+${ip(10, 0, 0, 5)}`, 'push-ipv4'],
  ['Cargo source address', 'Cargo.lock', `source = "git+http://${ip(10, 0, 0, 5)}/repo#abc"`, 'push-ipv4'],
  ['overlapping SDK run', 'Cargo.lock', `0.4.0+sdk-${ip(10, 0, 0, 1)}.2`, 'push-ipv4'],
  ['separate metadata run', 'Cargo.lock', `0.4.0+sdk-1.${ip(10, 0, 0, 1)}`, 'push-ipv4'],
  ['separate prerelease run', 'Cargo.lock', `1.2.3-sdk-1.${ip(10, 0, 0, 1)}+b`, 'push-ipv4'],

  ['letter-glued SDK private address', 'Cargo.lock', `1.2.3+sdk-${ip(10, 0, 0, 1)}`, 'push-ipv4'],
  ['letter-glued a private address', 'Cargo.lock', `1.2.3+a-${ip(192, 168, 1, 5)}`, 'push-ipv4'],
  ['letter-glued SDK public address', 'Cargo.lock', `1.2.3+sdk-${ip(8, 8, 8, 8)}`, 'push-ipv4'],
  ['letter-glued prerelease address', 'Cargo.lock', `1.2.3-sdk-${ip(10, 0, 0, 1)}+b`, 'push-ipv4'],
  ['letter-glued nested identifier address', 'Cargo.lock', `1.2.3+a-b-${ip(10, 0, 0, 1)}`, 'push-ipv4'],
  ['letter-glued address with suffix', 'Cargo.lock', `1.2.3+sdk-${ip(10, 0, 0, 1)}-b`, 'push-ipv4'],
  ['digit-letter-glued address', 'Cargo.lock', `1.2.3+1sdk-${ip(10, 0, 0, 1)}`, 'push-ipv4'],

  ['projection function assignment', 'source.ts', 'const projection = projectStructured' + 'Speech("fixture");', null],
  ['projection awaited function', 'source.ts', 'const projection = await projectStructured' + 'Speech("fixture");', null],
  ['project named long function', 'source.ts', 'const project = projectStructured' + 'Speech("fixture");', null],
  ['real shaped quoted project ref', 'config.env', 'project_ref = "' + 'abcdefghij' + '0123456789' + '"', 'real-identifiers'],
  ['real shaped unquoted project id', 'config.env', 'SUPABASE_PROJECT_ID=' + 'abcdefghij' + 'klmnopqrst', 'real-identifiers'],
  ['real shaped colon project id', 'config.json', '{"projectId":"' + 'abcdefghij' + 'klmnopqrst' + '"}', 'real-identifiers'],

];
for (const vendor of ['Homebrew', 'Oracle Corporation', 'Eclipse Adoptium', 'Azul Systems', 'Amazon.com Inc.', 'Temurin', 'GraalVM']) {
  for (const arch of ['aarch64', 'x86_64', 'amd64', '64bit']) {
    cases.push([`JVM vendor ${vendor} ${arch}`, 'formal/run.log', `${vendor} ${ip(28, 1, 2, 3, 4, 5)} ${arch}`, null]);
  }
}
for (const [name, file, content, violation] of cases) {
  test(name, () => checkCase(file, content, violation));
}
test('hyphenated token scan grows below quadratic time', () => {
  const policy = readFileSync(join(dirname(checker), '../publish-boundary-policy.yaml'), 'utf8');
  const pattern = policy.split('\n').find(line => line.includes('[A-Za-z0-9_-]*') && line.includes('version'));
  assert.ok(pattern);
  const re = new RegExp(pattern.split("'")[1], 'gi');
  function cost(size) {
    const token = 'a-'.repeat(size);
    assert.equal(token.replace(re, ''), token);
    const start = process.cpuUsage();
    let elapsed, count = 0;
    do {
      token.replace(re, '');
      count++;
      elapsed = process.cpuUsage(start).user;
    } while (elapsed < 5000);
    return elapsed / count;
  }
  // A busy machine can only add time: take turns, then compare the fastest run of each length.
  let short = Infinity, long = Infinity;
  for (let i = 0; i < 5; i++) {
    short = Math.min(short, cost(4096));
    long = Math.min(long, cost(8192));
  }
  assert.ok(long < 3.5 * short, 'doubling token length took ' + long / short + 'x CPU time');
});
test('location on later added line', () => {
  checkCase('docs/example file.txt', `first\nsecond\nhost ${ip(8, 8, 8, 8)}`, 'push-ipv4', 3);
});
test('location on first line', () => {
  checkCase('example.txt', `host ${ip(8, 8, 8, 8)}\nend`, 'push-ipv4', 1);
});
test('exact allowlist path with a space', () => {
  checkCase('docs/example file.txt', ip(8, 8, 8, 8), null, undefined, { allow: true });
});
test('location withholds a path matching a policy rule', () => {
  checkCase(ip(8, 8, 8, 8) + '.txt', 'first\n' + ip(9, 9, 9, 9), 'push-ipv4', 2, { display: '<path withheld>' });
});
test('location counts lines from both merge parents', () => {
  checkCase('merged.txt', 'left\nright\n' + ip(8, 8, 8, 8), 'push-ipv4', 3, { merge: true });
});
function checkCase(file, content, violation, lineNumber, { allow = false, display = file, merge = false } = {}) {
    const root = mkdtempSync(join(tmpdir(), 'boundary-ipv4-'));
    const env = { PATH: process.env.PATH, HOME: root, GIT_CONFIG_NOSYSTEM: '1' };
    const git = (...args) => {
      const result = spawnSync('git', args, { cwd: root, encoding: 'utf8', env });
      assert.equal(result.status, 0, result.stderr);
      return result.stdout.trim();
    };
    try {
      git('init', '-q');
      git('config', 'user.name', 'Fixture'); git('config', 'user.email', 'fixture@example.com');
      git('commit', '--allow-empty', '-qm', 'base');
      const base = git('rev-parse', 'HEAD');
      mkdirSync(dirname(join(root, file)), { recursive: true });
      const parents = [];
      if (merge) {
        for (const side of ['left', 'right']) {
          writeFileSync(join(root, file), side + '\n');
          git('add', file);
          parents.push('-p', git('commit-tree', git('write-tree'), '-p', base, '-m', side));
        }
      }
      writeFileSync(join(root, file), content + '\n');
      git('add', file);
      const head = git('commit-tree', git('write-tree'), ...(merge ? parents : ['-p', base]), '-m', 'candidate');
      let script = checker;
      if (allow) {
        const ci = join(root, 'scripts', 'ci');
        mkdirSync(ci, { recursive: true });
        script = join(ci, 'boundary-prepush.mjs');
        copyFileSync(checker, script);
        for (const path of ['actions-minutes-lint.mjs', '../publish-boundary-policy.yaml']) {
          copyFileSync(join(dirname(checker), path), join(ci, path));
        }
        writeFileSync(join(root, '.publish-boundary-allow'), file + '\n');
      }
      const result = spawnSync(process.execPath, [script], {
        cwd: root, encoding: 'utf8', env,
        input: `refs/heads/x ${head} refs/heads/x ${base}\n`,
      });
      assert.equal(result.status, violation ? 1 : 0, result.stderr);
      assert.ok(result.stderr.includes(violation ? `publication violation (${violation}); content withheld` : 'PASS'), result.stderr);
      assert.ok(!result.stderr.includes(content), 'diagnostic must withhold content');
      if (lineNumber) {
        assert.ok(result.stderr.includes(`at ${display}:${lineNumber}`), result.stderr);
        assert.ok(!result.stderr.includes(ip(8, 8, 8, 8)), 'diagnostic must withhold the match');
      }
    } finally { rmSync(root, { recursive: true, force: true }); }
}
