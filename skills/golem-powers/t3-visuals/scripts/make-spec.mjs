import { realpathSync, readFileSync, writeFileSync, mkdirSync, readdirSync } from 'node:fs';
import { resolve, join, dirname } from 'node:path';
import { pathToFileURL, fileURLToPath } from 'node:url';
// AIDEV-NOTE: narration is a real asker/expert conversation (6–14 turns per card), written by the
// claude.judgment role. Its model comes from standards/model-roles.json (the one place models are named).
// These are light checks only; audio-dashboard's `adash check` owns the real listen lint.
const SPEAKERS = ['asker', 'expert'];
const ROLES = resolve(dirname(fileURLToPath(import.meta.url)), '../../../../standards/model-roles.json');
export const authorModel = () => JSON.parse(readFileSync(ROLES, 'utf8')).roles['claude.judgment'].model;
const WEEKDAY = '(?:monday|tuesday|wednesday|thursday|friday|saturday|sunday)';
const PART = '(?:morning|afternoon|evening|night)';
// An opening time phrase must be followed by a comma: "On Tuesday evening, ...", "At 7 pm, ...".
const TIME_OPENER = new RegExp(`^(?:(?:on|by|last|next|this)\\s+${WEEKDAY}(?:\\s+${PART})?|${WEEKDAY}(?:\\s+${PART})?|yesterday|tomorrow|at\\s+(?:noon|midnight|\\d{1,2}(?::\\d{2})?(?:\\s*[ap]\\.?m\\.?)?)|(?:in|after|within)\\s+(?:\\S+\\s+)?(?:seconds?|minutes?|hours?|days?|weeks?))\\b`, 'i');
// A time word used as the subject ("Yesterday was quiet") is not an opening phrase.
const SUBJECT_VERB = /^\s*(?:is|was|were|will|has|had|looks|looked|seems|seemed|felt|feels)\b/i;
const QUOTES = /["“”„«»‘]|(?:^|[\s(])'/;
const words = (text) => text.trim().split(/\s+/).filter(Boolean).length;
function checkSpoken(where, text) {
  if (QUOTES.test(text)) throw Error(`${where}: no quotation marks in spoken text`);
  if (/\btriag/i.test(text)) throw Error(`${where}: say sorting instead of triage`);
  for (const sentence of text.trim().split(/(?<=[.!?])\s+/)) {
    const m = TIME_OPENER.exec(sentence);
    if (m && sentence[m[0].length] !== ',' && !SUBJECT_VERB.test(sentence.slice(m[0].length))) throw Error(`${where}: put a comma after the opening time phrase "${m[0]}"`);
  }
}
export function validate(story) {
  if (!/^[a-z][a-z0-9-]*$/.test(story.id) || !story.title || !story.source || !story.scenes?.length) throw Error('story metadata missing');
  if (story.writtenBy !== authorModel()) throw Error('writtenBy must be the claude.judgment model from standards/model-roles.json');
  const ids = new Set();
  for (const s of story.scenes) {
    if (!/^[a-z][a-z0-9-]*$/.test(s.id) || ids.has(s.id)) throw Error('invalid/duplicate scene id');
    ids.add(s.id);
    if ('fact' in s || 'verdict' in s) throw Error(`${s.id}: fact + verdict is retired; write the scene as conversation turns`);
    if (!Array.isArray(s.turns) || s.turns.length < 6 || s.turns.length > 14) throw Error(`${s.id}: write 6 to 14 conversation turns per card`);
    s.turns.forEach((t, i) => {
      const keys = t && typeof t === 'object' ? Object.keys(t) : [];
      if (keys.length !== 1 || !SPEAKERS.includes(keys[0]) || typeof t[keys[0]] !== 'string' || !t[keys[0]].trim()) throw Error(`${s.id} turn ${i + 1}: one {asker|expert: text} entry`);
      if (keys[0] !== SPEAKERS[i % 2]) throw Error(`${s.id} turn ${i + 1}: the asker opens and speakers alternate`);
      if (keys[0] === 'expert' && !/[.!?]$/.test(t.expert.trim())) throw Error(`${s.id} turn ${i + 1}: the expert explains in full sentences`);
      checkSpoken(`${s.id} turn ${i + 1}`, t[keys[0]]);
    });
    if (s.turns.length % 2) throw Error(`${s.id}: end on the expert's deeper answer`);
    if (!s.label || !s.detail || !Number.isFinite(s.value)) throw Error(`${s.id}: visual fields missing`);
    // Card text is only short pointers; every fact the listener needs is said aloud.
    if (words(s.label) > 6 || (s.caption && words(s.caption) > 8)) throw Error(`${s.id}: label and caption are short pointers (at most 6 and 8 words)`);
  }
  return story;
}
export function makeSpec(story, out, voices) {
  validate(story);
  for (const who of SPEAKERS) {
    if (!voices?.[who]?.profile) throw Error(`pass an installed NarrationLayer profile for the ${who}, never a guessed voice`);
    const pitch = voices[who].pitchCeilingHz;
    if (!Number.isFinite(pitch) || pitch <= 0) throw Error(`pass a positive voice-specific pitchCeilingHz for the ${who}`);
  }
  mkdirSync(join(out, 'cards'), { recursive:true });
  const allowed = new Set(story.scenes.map(s=>s.id+'.md'));
  const extras = readdirSync(join(out,'cards')).filter(name=>!allowed.has(name));
  if (extras.length) throw Error('Unordered card files: '+extras.join(', ')+'. Use a fresh author folder or explicitly remove reviewed scaffold files.');
  const order = { dashboardId:story.id, title:story.title, cardsDir:'cards', sections:[{sectionKey:'story',title:story.title,cards:story.scenes.map(s=>s.id)}] };
  writeFileSync(join(out,'ORDER.json'), JSON.stringify(order,null,2));
  // Plugin clip budgets: host questions at most 15 words, expert answers at most 65.
  writeFileSync(join(out,'voices.json'), JSON.stringify({
    asker:{provider:'narrationlayer',profile:voices.asker.profile,pitchCeilingHz:voices.asker.pitchCeilingHz,role:'host',maxWords:15},
    expert:{provider:'narrationlayer',profile:voices.expert.profile,pitchCeilingHz:voices.expert.pitchCeilingHz,role:'expert',maxWords:65},
  },null,2));
  story.scenes.forEach((s, i) => {
    // adash requires an intro card first in each section; later cards carry no listener response.
    const clips = s.turns.map(t => { const [who, text] = Object.entries(t)[0]; return `  - ${who}: ${JSON.stringify(text)}`; }).join('\n');
    writeFileSync(join(out,'cards',s.id+'.md'), `cardKey: ${s.id}\ntitle: ${JSON.stringify(s.label)}\nresponse: ${i ? 'none' : 'intro'}\nclips:\n${clips}\ntext:\n  - ${JSON.stringify(s.label)}\ndetails:\n  - ${JSON.stringify(s.detail)}\n<!--\nSources: ${story.source.replaceAll('<','&lt;').replaceAll('>','&gt;')}\n-->\n`);
  });
  writeFileSync(join(out,'story.json'), JSON.stringify(story,null,2));
}
function isMain() {
  if (!process.argv[1]) return false;
  try { return import.meta.url === pathToFileURL(realpathSync(process.argv[1])).href; }
  catch { return false; }
}

if (isMain()) {
  const [, ,input,out,expertProfile,expertPitch,askerProfile,askerPitch] = process.argv;
  makeSpec(JSON.parse(readFileSync(input,'utf8')),resolve(out),{expert:{profile:expertProfile,pitchCeilingHz:Number(expertPitch)},asker:{profile:askerProfile,pitchCeilingHz:Number(askerPitch)}});
  console.log(`Author folder: ${resolve(out)}; next: adash check, cross-vendor fact check, adash narrate`);
}
