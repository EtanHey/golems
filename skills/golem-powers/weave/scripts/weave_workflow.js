export const meta = {
  name: 'weave-reader-loop',
  description: 'Weave reader rounds from weave_loop.py: next, read, ingest, questions, until two dry rounds',
  whenToUse: 'The lead chose the workflow engine in the run plan and already ran discover, prepare, batches and weave_loop.py init',
  phases: [
    { title: 'Plan', detail: 'a helper agent runs weave_loop.py and reports the round' },
    { title: 'Read', detail: 'one reader per round item, in waves' },
  ],
}

// Worked example for the "inner-looping dynamic workflow" engine of the weave skill's first step.
// A workflow script has no file access, so the round state lives in scripts/weave_loop.py and a
// small helper agent runs it. The script only decides what runs next.
//
// The inner loop is weave_loop.py's own: a reader that cannot confirm a claim writes
// verified:false, the next round gets a verify item for it, and a round is dry only when it
// found nothing new and left nothing unverified. Two dry rounds in a row (the second a
// confirmation sweep) set DRY_STOP. Synthesis happens after this workflow, never inside it.
//
// args: flat strings and numbers only (the runtime drops nested objects).
//   workdir, bank, skillDir   absolute paths: weave workdir, question bank, this skill's folder
//   readerModel, opsModel     resolved ids (node scripts/model-roles.mjs <role>); required, never inherited
//   readerEffort, opsEffort   optional effort per role
//   wave                      readers in flight at once, 1..12 (12 = the harness's cap); default 5
//   retries                   extra tries for a reader whose output file is missing; default 1
// Never fast: agent() has no fast option, and no fast or priority setting is passed anywhere.

const need = (name) => {
  const value = args && args[name]
  if (typeof value !== 'string' || !value.trim()) throw new Error(`args.${name} is required`)
  return value
}
const WD = need('workdir'), BANK = need('bank'), SKILL = need('skillDir')
const READER = need('readerModel'), OPS = need('opsModel')
const READER_EFFORT = args.readerEffort || undefined, OPS_EFFORT = args.opsEffort || undefined
const WAVE = Math.min(12, Math.max(1, Number(args.wave) || 5))
const RETRIES = Math.max(0, Number.isInteger(args.retries) ? args.retries : 1)
const LOOP = `python3 "${SKILL}/scripts/weave_loop.py"`

const ITEM = {
  type: 'object',
  properties: { key: { type: 'string' }, kind: { type: 'string' }, target: { type: 'string' },
    why: { type: 'string' }, out: { type: 'string' } },
  required: ['key', 'kind', 'target', 'why', 'out'],
}
const SNAPSHOT = {
  type: 'object',
  properties: {
    exit_code: { type: 'integer' }, stderr_tail: { type: 'string' },
    status: { type: 'string' }, stop_reason: { type: ['string', 'null'] }, dry_streak: { type: 'integer' },
    round: { type: ['integer', 'null'] }, ingested: { type: ['boolean', 'null'] },
    items: { type: 'array', items: ITEM }, missing: { type: 'array', items: { type: 'string' } },
    unverified: { type: 'integer' }, questions_pending: { type: 'integer' },
  },
  required: ['exit_code', 'status', 'dry_streak', 'round', 'items', 'missing'],
}
const RECEIPT = {
  type: 'object',
  properties: { key: { type: 'string' }, findings: { type: 'integer' }, note: { type: 'string' } },
  required: ['key', 'findings'],
}

// One weave_loop.py command, then the read-only `round` snapshot. Exit 3 is BACKSTOP_HIT.
async function loop(command, extra = '') {
  const step = command === 'round' ? '' : `${LOOP} ${command} --workdir "${WD}" ${extra} > /dev/null`.trim()
  const prompt = [
    'You run weave loop commands. Run exactly the commands below, in order, with your shell tool.',
    'Edit no file and run nothing else. Return the JSON the last command prints, field for field,',
    'plus exit_code (the first command\'s exit code; 0 if there is only one command) and',
    'stderr_tail (the last 20 lines of the first command\'s stderr, or "").',
    '```bash',
    ...(step ? [step] : []),
    `${LOOP} round --workdir "${WD}"`,
    '```',
  ].join('\n')
  const snap = await agent(prompt, { label: `loop:${command}`, phase: 'Plan', model: OPS, effort: OPS_EFFORT, schema: SNAPSHOT })
  if (snap == null) throw new Error(`loop helper died on ${command}; state is unchanged or on disk, rerun to resume`)
  if (snap.exit_code === 3) return { ...snap, status: 'BACKSTOP_HIT' }
  if (snap.exit_code !== 0) throw new Error(`weave_loop.py ${command} exited ${snap.exit_code}: ${snap.stderr_tail || ''}`)
  return snap
}

// Static text first and identical for every reader (cache shape); the item goes last.
const READER_BRIEF = [
  'You are a weave reader. Follow the miner contract in',
  `${SKILL}/references/run-lifecycle.md (sections 2a and "Miner prompt skeleton") and the question bank at ${BANK}.`,
  'Act on the ITEM by its kind: mine or widen = read that session\'s prepared context; regather = answer the',
  'item\'s question from that session; verify = check the claim in "why" against its cited source;',
  'redteam = try to refute the earlier work whose key is the target.',
  'Write findings as JSON lines to the item\'s exact "out" path, and write an empty file when you find nothing.',
  'Every claim you could not confirm carries "verified": false; a verify item answers with "verified": true or false',
  'for the same target and claim. Return only the receipt: the item key and how many lines you wrote.',
].join('\n')

async function readWave(items) {
  // One flat parallel() per wave; never nested.
  return parallel(items.map((item) => () => agent(`${READER_BRIEF}\n\nITEM:\n${JSON.stringify(item)}`,
    { label: `read:${item.kind}:${item.key.slice(0, 8)}`, phase: 'Read', model: READER, effort: READER_EFFORT, schema: RECEIPT })))
}

// Read every item whose output is missing on disk; disk outranks receipts. Returns keys still missing.
async function readRound(snap) {
  let todo = snap.items.filter((item) => snap.missing.includes(item.key))
  for (let attempt = 0; todo.length && attempt <= RETRIES; attempt++) {
    if (attempt) log(`round ${snap.round}: retrying ${todo.length} reader(s) with no output file`)
    for (let i = 0; i < todo.length; i += WAVE) await readWave(todo.slice(i, i + WAVE))
    const check = await loop('round')
    todo = check.items.filter((item) => check.missing.includes(item.key))
  }
  return todo.map((item) => item.key)
}

let snap = await loop('round')
while (snap.status === 'RUNNING') {
  // A round that is planned but not ingested (a resumed run) is finished before a new one starts.
  if (!(snap.round && snap.ingested === false)) {
    snap = await loop('next')
    if (snap.status !== 'RUNNING') break
  }
  if (!snap.items.length) throw new Error(`round ${snap.round} has no items: coverage defect`)
  const dead = await readRound(snap)
  if (dead.length) {
    // Never ingest a round with a missing receipt: that would count lost coverage as dry.
    log(`round ${snap.round}: ${dead.length} reader(s) produced no output after ${RETRIES} retr${RETRIES === 1 ? 'y' : 'ies'}`)
    return { status: 'COVERAGE_LOSS', round: snap.round, dead }
  }
  snap = await loop('ingest', `--round ${snap.round}`)
  log(`round ${snap.round}: ${snap.status}, dry streak ${snap.dry_streak}, ${snap.unverified ?? 0} unverified`)
  if (snap.status === 'RUNNING') snap = await loop('questions', `--bank "${BANK}"`)
}
if (snap.status === 'DRY_STOP') log('two dry rounds: SYNTHESIZE (harvest findings, then weave-run.py aggregate)')
return { status: snap.status, stop_reason: snap.stop_reason ?? null, rounds: snap.round, dry_streak: snap.dry_streak }
