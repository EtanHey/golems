import assert from 'node:assert/strict';
import { test } from 'node:test';
import { readFileSync, mkdtempSync, mkdirSync } from 'node:fs';
import { execFileSync, spawnSync } from 'node:child_process';
import { fileURLToPath } from 'node:url';
import { validate, makeSpec } from '../scripts/make-spec.mjs';
const work=process.env.EXPLAINER_TEST_WORK??fileURLToPath(new URL('../../../../docs.local/t3-visuals-tests/',import.meta.url));
mkdirSync(work,{recursive:true});
const path='skills/golem-powers/t3-visuals/SKILL.md';
const skill=process.env.T3_VISUALS_REF?execFileSync('git',['show',`${process.env.T3_VISUALS_REF}:${path}`],{encoding:'utf8'}):readFileSync(new URL('../SKILL.md',import.meta.url),'utf8');
const story=JSON.parse(readFileSync(new URL('../examples/filter.json',import.meta.url),'utf8'));
test('explainer asks route to workflow, plugin and real audits',()=>{
 assert.match(skill,/For an explainer, narrated walkthrough or interactive teaching scene/);
 assert.match(skill,/workflows\/explainer\.md/);assert.match(skill,/audio-dashboard:adash narrate/);assert.match(skill,/overflow\/contrast audits/);
});
test('public fixture matches its executable filter example',()=>{
 assert.deepEqual(story.scenes.map(s=>s.value),[3,[10,20,30].filter(p=>p<=20).length,2]);validate(story);
});
test('cadence refuses short facts, long verdicts, absent number and duplicate IDs',()=>{
 for(const patch of [{fact:'There are three records. They stay present before filtering begins. Every original record remains available here.'},{verdict:'All stay. Three remain.'},{fact:'Too short.'},{verdict:'This verdict runs past six words by far.'},{fact:'The filter keeps matching records while its condition determines which items remain available for the following operation.'},{id:story.scenes[1].id}]){
  const candidate=structuredClone(story);Object.assign(candidate.scenes[0],patch);assert.throws(()=>validate(candidate));
 }
});
test('generator emits plugin author job that real adash check can consume',()=>{
 // Caller provides durable scratch; no system temporary-directory writes.
 const dir=mkdtempSync(work+'/author-');makeSpec(story,dir,'example-profile',260);
 const order=JSON.parse(readFileSync(dir+'/ORDER.json'));assert.deepEqual(order.sections[0].cards,['input','filter','decision']);
 assert.equal(JSON.parse(readFileSync(dir+'/voices.json')).expert.provider,'narrationlayer');
 assert.equal(JSON.parse(readFileSync(dir+'/voices.json')).expert.pitchCeilingHz,260);
 assert.match(readFileSync(dir+'/cards/filter.md','utf8'),/response: intro/);
});
test('embed accepts plugin milliseconds and refuses unpassed or misaligned clips',{skip:spawnSync('ffmpeg',['-version'],{stdio:'ignore'}).status!==0},async()=>{
 const {writeFileSync,mkdirSync,existsSync}=await import('node:fs');
 const {join,resolve}=await import('node:path');
 const dir=mkdtempSync(work+'/embed-');
 const storyPath=resolve(new URL('../examples/filter.json',import.meta.url).pathname),embed=resolve(new URL('../scripts/embed.mjs',import.meta.url).pathname);
 const clips=story.scenes.map(s=>{
  const key=s.id+'-01',folder=join(dir,'clips',key);mkdirSync(folder,{recursive:true});
  const words=(s.fact+' '+s.verdict).split(/\s+/).map((word,i)=>({word,startMs:i*100,endMs:(i+1)*100}));
  writeFileSync(join(folder,'words.json'),JSON.stringify(words));
  execFileSync('ffmpeg',['-v','error','-f','lavfi','-i','anullsrc=r=24000:cl=mono','-t',String(words.length/10+.1),join(folder,'audio.mp3')]);
  return {clipKey:key,check:{status:'passed'},words:`clips/${key}/words.json`,audio:`clips/${key}/audio.mp3`};
 });
 const manifest={sections:[{cards:[{clips}]}]},manifestPath=join(dir,'dashboard.json'),out=join(dir,'test-only.html');
 writeFileSync(manifestPath,JSON.stringify(manifest));
 execFileSync(process.execPath,[embed,storyPath,dir,out]);assert.ok(existsSync(out));
 clips[0].check.status='failed';writeFileSync(manifestPath,JSON.stringify(manifest));
 assert.throws(()=>execFileSync(process.execPath,[embed,storyPath,dir,out],{stdio:'pipe'}),/narration not passed/);
 clips[0].check.status='passed';writeFileSync(manifestPath,JSON.stringify(manifest));
 const wordsPath=join(dir,clips[0].words);const words=JSON.parse(readFileSync(wordsPath));words[0].word='wrong';writeFileSync(wordsPath,JSON.stringify(words));
 assert.throws(()=>execFileSync(process.execPath,[embed,storyPath,dir,out],{stdio:'pipe'}),/timing\/script mismatch/);
});
test('generator refuses unordered scaffold cards before overwriting the author job',async()=>{
 const {writeFileSync,mkdirSync,existsSync}=await import('node:fs');
 const dir=mkdtempSync(work+'/strays-');mkdirSync(dir+'/cards');
 writeFileSync(dir+'/cards/shelf-move.md','unrelated sample card');
 assert.throws(()=>makeSpec(story,dir,'example-profile',260),/Unordered card.*shelf-move\.md/);
 assert.equal(existsSync(dir+'/ORDER.json'),false,'refusal happens before overwriting metadata');
});
test('generator refuses a missing or invalid pitch ceiling before creating a job',()=>{
 const dir=mkdtempSync(work+'/pitch-');
 for(const pitch of [undefined,0,-1,NaN,Infinity])assert.throws(()=>makeSpec(story,dir,'example-profile',pitch),/positive voice-specific pitchCeilingHz/);
});
test('source text cannot terminate the generated HTML source comment',()=>{
 const dir=mkdtempSync(work+'/source-comment-');
 const candidate=structuredClone(story);candidate.source='Source --> stray --!> <script> example';
 makeSpec(candidate,dir,'example-profile',260);
 const card=readFileSync(dir+'/cards/input.md','utf8');
 assert.equal(card.includes('--!>'),false);
 assert.equal(card.includes('<script>'),false);
 assert.equal(card.split('-->').length-1,1,'only the generated wrapper closes the source comment');
});

test('catalog preserves chart triggers and explainer range',()=>{for(const word of ['Show','visualize','chart','diagram','compare','status board','narrated explainers'])assert.ok(skill.split('\n')[2].includes(word));assert.ok(skill.split('\n')[2].split('\"')[1].length<=120)});

test('embed refuses a missing template marker without media tools',async()=>{
 const {writeFileSync}=await import('node:fs');
 const dir=mkdtempSync(work+'/marker-'),bad=dir+'/no-marker.html';
 writeFileSync(bad,'<html>no data marker</html>');
 const embed=fileURLToPath(new URL('../scripts/embed.mjs',import.meta.url));
 const source=fileURLToPath(new URL('../examples/filter.json',import.meta.url));
 assert.throws(()=>execFileSync(process.execPath,[embed,source,dir,dir+'/output.html',bad],{env:{...process.env,PATH:''},stdio:'pipe'}),/missing explainer data marker/);
});
