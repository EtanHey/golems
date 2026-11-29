import { readFileSync, writeFileSync, mkdirSync, readdirSync } from 'node:fs';
import { resolve, join } from 'node:path';
import { pathToFileURL } from 'node:url';
export function validate(story) {
  if (!/^[a-z][a-z0-9-]*$/.test(story.id) || !story.title || !story.source || !story.scenes?.length) throw Error('story metadata missing');
  const ids = new Set();
  for (const s of story.scenes) {
    if (!/^[a-z][a-z0-9-]*$/.test(s.id) || ids.has(s.id)) throw Error('invalid/duplicate scene id');
    ids.add(s.id);
    if (/[.!?]\s+\S/.test(s.fact.trim()) || /[.!?]\s+\S/.test(s.verdict.trim())) throw Error(`${s.id}: fact and verdict must each be one sentence`);
    const n = s.fact.trim().split(/\s+/).length, v = s.verdict.trim().split(/\s+/).length;
    if (n < 14 || n > 20 || v < 3 || v > 6) throw Error(`${s.id}: long + verdict word counts ${n}/${v}`);
    if (!/\d|\b(one|two|three|four|five|six|seven|eight|nine|ten|eleven|twelve|thirteen|fourteen|fifteen|sixteen|seventeen|eighteen|nineteen|twenty|thirty|forty|fifty|sixty|seventy|eighty|ninety|hundred|thousand|million|billion|percent|seconds?|minutes?|hours?)\b/i.test(s.fact)) throw Error(`${s.id}: fact needs a number or time`);
    if (!s.label || !s.detail || !Number.isFinite(s.value)) throw Error(`${s.id}: visual fields missing`);
  }
  return story;
}
export function makeSpec(story, out, profile, pitchCeilingHz) {
  validate(story);
  if (!profile) throw Error('pass an installed NarrationLayer profile, never a guessed voice');
  if (!Number.isFinite(pitchCeilingHz) || pitchCeilingHz <= 0) throw Error('pass a positive voice-specific pitchCeilingHz');
  mkdirSync(join(out, 'cards'), { recursive:true });
  const allowed = new Set(story.scenes.map(s=>s.id+'.md'));
  const extras = readdirSync(join(out,'cards')).filter(name=>!allowed.has(name));
  if (extras.length) throw Error('Unordered card files: '+extras.join(', ')+'. Use a fresh author folder or explicitly remove reviewed scaffold files.');
  const order = { dashboardId:story.id, title:story.title, cardsDir:'cards', sections:[{sectionKey:'story',title:story.title,cards:story.scenes.map(s=>s.id)}] };
  writeFileSync(join(out,'ORDER.json'), JSON.stringify(order,null,2));
  writeFileSync(join(out,'voices.json'), JSON.stringify({expert:{provider:'narrationlayer',profile,pitchCeilingHz,role:'expert',maxWords:30}},null,2));
  for (const s of story.scenes) {
    // Intro clips admit the concise 17–26 word cadence without padding to answer-clip length.
    writeFileSync(join(out,'cards',s.id+'.md'), `cardKey: ${s.id}\ntitle: ${JSON.stringify(s.label)}\nresponse: intro\nclips:\n  - expert: ${JSON.stringify(s.fact+' '+s.verdict)}\ntext:\n  - ${JSON.stringify(s.label)}\ndetails:\n  - ${JSON.stringify(s.detail)}\n<!--\nSources: ${story.source.replaceAll('<','&lt;').replaceAll('>','&gt;')}\n-->\n`);
  }
  writeFileSync(join(out,'story.json'), JSON.stringify(story,null,2));
}
if (process.argv[1] && import.meta.url === pathToFileURL(resolve(process.argv[1])).href) {
  const [, ,input,out,profile,pitch] = process.argv;
  makeSpec(JSON.parse(readFileSync(input,'utf8')),resolve(out),profile,Number(pitch));
  console.log(`Author folder: ${resolve(out)}; next: adash check, cross-vendor fact check, adash narrate`);
}
