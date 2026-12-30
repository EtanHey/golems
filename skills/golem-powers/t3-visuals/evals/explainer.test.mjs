import assert from 'node:assert/strict';
import { test } from 'node:test';
import { readFileSync, mkdtempSync, mkdirSync } from 'node:fs';
import { execFileSync, spawnSync } from 'node:child_process';
import { fileURLToPath } from 'node:url';
import { validate, makeSpec, authorModel } from '../scripts/make-spec.mjs';
const roles=JSON.parse(readFileSync(new URL('../../../../standards/model-roles.json',import.meta.url),'utf8')).roles;
const work=process.env.EXPLAINER_TEST_WORK??fileURLToPath(new URL('../../../../docs.local/t3-visuals-tests/',import.meta.url));
mkdirSync(work,{recursive:true});
const atRef=(path,local)=>process.env.T3_VISUALS_REF?execFileSync('git',['show',`${process.env.T3_VISUALS_REF}:${path}`],{encoding:'utf8'}):readFileSync(new URL(local,import.meta.url),'utf8');
const skill=atRef('skills/golem-powers/t3-visuals/SKILL.md','../SKILL.md');
const workflow=atRef('skills/golem-powers/t3-visuals/workflows/explainer.md','../workflows/explainer.md');
const story=JSON.parse(readFileSync(new URL('../examples/filter.json',import.meta.url),'utf8'));
const voices={expert:{profile:'example-profile',pitchCeilingHz:260},asker:{profile:'example-asker',pitchCeilingHz:300}};
test('explainer asks route to workflow, plugin and real audits',()=>{
 assert.match(skill,/For an explainer, narrated walkthrough or interactive teaching scene/);
 assert.match(skill,/workflows\/explainer\.md/);assert.match(skill,/audio-dashboard:adash narrate/);assert.match(skill,/overflow\/contrast audits/);
});
test('narration rule is a real claude.judgment conversation, not the retired fact plus verdict cadence',()=>{
 const text=(skill+' '+workflow).replace(/\s+/g,' ');
 assert.match(text,/real conversation/i);assert.match(text,/written by the `claude\.judgment`.*never a cheap tier/i);assert.equal(story.writtenBy,authorModel());assert.match(text,/6(?: to |–|-)14 turns per card/);
 assert.match(text,/every fact the listener needs is said aloud/i);assert.match(text,/short pointers/i);
 assert.match(text,/first time a lane term appears, say what it is/i);
 assert.match(text,/comma after an opening time phrase/i);assert.match(text,/no quotation marks in spoken text/i);assert.match(text,/sorting.*instead of.*triage/i);
 assert.doesNotMatch(text,/14 to 20 words|3 to 6 word verdict|long \+ verdict/i);
});
test('public fixture matches its executable filter example',()=>{
 assert.deepEqual(story.scenes.map(s=>s.value),[3,[10,20,30].filter(p=>p<=20).length,2]);validate(story);
});
const turn=(c,i,text)=>{c.scenes[0].turns[i]={[Object.keys(c.scenes[0].turns[i])[0]]:text};return c};
test('conversation rule accepts a long Opus conversation with no word-count cadence',()=>{
 const candidate=structuredClone(story);
 // The retired cadence would refuse this: no fact, no verdict, expert turns far past 20 words.
 assert.ok(candidate.scenes.every(s=>!('fact' in s)&&!('verdict' in s)));
 assert.ok(candidate.scenes[0].turns[1].expert.split(/\s+/).length>20);
 validate(candidate);
 candidate.scenes[0].turns.push({asker:'And one more deeper question?'},{expert:'Here is the deeper answer, in full sentences.'});validate(candidate);
});
test('conversation rule refuses bad turns, quotes, triage, missing time comma, non-Opus author and long pointers',()=>{
 const bad=[
  ['too few turns',/6 to 14/,c=>{c.scenes[0].turns=c.scenes[0].turns.slice(0,4)}],
  ['too many turns',/6 to 14/,c=>{const t=c.scenes[0].turns;while(t.length<16)t.push({asker:'Next?'},{expert:'Next answer.'})}],
  ['expert first',/asker opens/,c=>{c.scenes[0].turns.reverse()}],
  ['two askers in a row',/alternate/,c=>{c.scenes[0].turns[1]={asker:'Another question?'}}],
  ['ends on asker',/end on the expert/,c=>{c.scenes[0].turns.push({asker:'Dangling?'})}],
  ['unknown speaker',/one \{asker\|expert/,c=>{c.scenes[0].turns[1]={narrator:'Hello there.'}}],
  ['two speakers in one turn',/one \{asker\|expert/,c=>{c.scenes[0].turns[1]={expert:'One.',asker:'Two?'}}],
  ['straight quotes',/quotation marks/,c=>turn(c,1,'The rule says "twenty or less" here.')],
  ['curly quotes',/quotation marks/,c=>turn(c,1,'The rule says “twenty or less” here.')],
  ['single quotes',/quotation marks/,c=>turn(c,1,"The rule says 'twenty or less' here.")],
  ['triage',/sorting instead of triage/,c=>turn(c,1,'We triage the records first.')],
  ['time phrase without comma',/comma after the opening time phrase/,c=>turn(c,1,'On Tuesday evening the filter ran once.')],
  ['clock time without comma',/comma after the opening time phrase/,c=>turn(c,1,'It ran once. At 7 pm the filter ran again.')],
  ['expert fragment',/full sentences/,c=>turn(c,1,'Three records and a price')],
  ['cheap-tier author',/claude\.judgment model/,c=>{c.writtenBy=roles['claude.subagent.cheap'].model}],
  ['missing author',/claude\.judgment model/,c=>{delete c.writtenBy}],
  ['long label',/short pointers/,c=>{c.scenes[0].label='This label is far too long to be a short pointer'}],
  ['long caption',/short pointers/,c=>{c.scenes[0].caption='This caption runs on far too long to stay a short pointer'}],
  ['old fact and verdict',/retired/,c=>{delete c.scenes[0].turns;c.scenes[0].fact='Our illustrative list starts with three priced records, and every record remains present before any filtering begins.';c.scenes[0].verdict='All three start here.'}],
  ['duplicate id',/duplicate scene id/,c=>{c.scenes[0].id=c.scenes[1].id}],
 ];
 for(const [name,reason,patch] of bad){const candidate=structuredClone(story);patch(candidate);assert.throws(()=>validate(candidate),reason,name)}
 const ok=structuredClone(story);turn(ok,1,'On Tuesday evening, the filter ran once. At 7 pm, it ran again. Yesterday was quiet, and the records’ prices held.');validate(ok);
});
test('generator emits a two-voice conversation author job that real adash check can consume',()=>{
 // Caller provides durable scratch; no system temporary-directory writes.
 const dir=mkdtempSync(work+'/author-');makeSpec(story,dir,voices);
 const order=JSON.parse(readFileSync(dir+'/ORDER.json'));assert.deepEqual(order.sections[0].cards,['input','filter','decision']);
 const v=JSON.parse(readFileSync(dir+'/voices.json'));
 assert.equal(v.expert.provider,'narrationlayer');assert.equal(v.expert.role,'expert');assert.equal(v.expert.pitchCeilingHz,260);
 assert.equal(v.asker.provider,'narrationlayer');assert.equal(v.asker.role,'host');assert.equal(v.asker.profile,'example-asker');assert.equal(v.asker.pitchCeilingHz,300);
 assert.match(readFileSync(dir+'/cards/input.md','utf8'),/response: intro/);
 const card=readFileSync(dir+'/cards/filter.md','utf8');assert.match(card,/response: none/);
 assert.equal((card.match(/^  - (asker|expert): /gm)??[]).length,story.scenes[1].turns.length);
 assert.match(card,/^  - asker: "What does the filter/m);
});
test('embed joins each scene\'s passed turn clips and refuses unpassed or misaligned clips',{skip:spawnSync('ffmpeg',['-version'],{stdio:'ignore'}).status!==0},async()=>{
 const {writeFileSync,mkdirSync,existsSync}=await import('node:fs');
 const {join,resolve}=await import('node:path');
 const dir=mkdtempSync(work+'/embed-');
 const storyPath=resolve(new URL('../examples/filter.json',import.meta.url).pathname),embed=resolve(new URL('../scripts/embed.mjs',import.meta.url).pathname);
 const clips=story.scenes.flatMap(s=>s.turns.map((t,n)=>{
  const key=`${s.id}-${String(n+1).padStart(2,'0')}`,folder=join(dir,'clips',key);mkdirSync(folder,{recursive:true});
  const words=Object.values(t)[0].split(/\s+/).map((word,i)=>({word,startMs:i*100,endMs:(i+1)*100}));
  writeFileSync(join(folder,'words.json'),JSON.stringify(words));
  execFileSync('ffmpeg',['-v','error','-f','lavfi','-i','anullsrc=r=24000:cl=mono','-t',String(words.length/10+.1),join(folder,'audio.mp3')]);
  return {clipKey:key,check:{status:'passed'},words:`clips/${key}/words.json`,audio:`clips/${key}/audio.mp3`};
 }));
 const manifest={sections:[{cards:[{clips}]}]},manifestPath=join(dir,'dashboard.json'),out=join(dir,'test-only.html');
 writeFileSync(manifestPath,JSON.stringify(manifest));
 execFileSync(process.execPath,[embed,storyPath,dir,out]);assert.ok(existsSync(out));
 const html=readFileSync(out,'utf8'),data=JSON.parse(html.slice(html.indexOf('const DATA=')+11,html.indexOf(';\nconst $=')));
 assert.equal(data.clips.length,story.scenes.length);
 for(const [i,s] of story.scenes.entries()){
  const c=data.clips[i],spoken=s.turns.flatMap(t=>Object.values(t)[0].split(/\s+/));
  assert.equal(c.words.length,spoken.length,'every turn word is in the joined scene track');
  assert.equal(c.turnStarts.length,s.turns.length);assert.equal(c.turnStarts[0],0);
  for(let k=1;k<c.words.length;k++)assert.ok(c.words[k].start>=c.words[k-1].start,'joined word timings stay in order');
  assert.ok(c.words.at(-1).end<=c.duration+.05,'last word ends inside the joined audio');
 }
 clips[1].check.status='failed';writeFileSync(manifestPath,JSON.stringify(manifest));
 assert.throws(()=>execFileSync(process.execPath,[embed,storyPath,dir,out],{stdio:'pipe'}),/narration not passed/);
 clips[1].check.status='passed';writeFileSync(manifestPath,JSON.stringify(manifest));
 const wordsPath=join(dir,clips[1].words);const words=JSON.parse(readFileSync(wordsPath));words[0].word='wrong';writeFileSync(wordsPath,JSON.stringify(words));
 assert.throws(()=>execFileSync(process.execPath,[embed,storyPath,dir,out],{stdio:'pipe'}),/timing\/script mismatch/);
});
// The joined track decodes with every turn onset on its cue and the scene duration it claims. WAV clips keep the encoder under test out of the input.
const checkJoinedCues=async clipRate=>{
 const {writeFileSync,mkdirSync}=await import('node:fs');
 const {join,resolve}=await import('node:path');
 const dir=mkdtempSync(work+'/onsets-');
 const storyPath=resolve(new URL('../examples/filter.json',import.meta.url).pathname),embed=resolve(new URL('../scripts/embed.mjs',import.meta.url).pathname);
 // Decode with ffmpeg (as browsers do, honoring gapless headers) and find the first loud sample after a time.
 const decode=file=>{const rate=Number(execFileSync('ffprobe',['-v','error','-select_streams','a:0','-show_entries','stream=sample_rate','-of','csv=p=0',file],{encoding:'utf8'}));const b=execFileSync('ffmpeg',['-v','error','-i',file,'-f','f32le','-ac','1','pipe:1'],{maxBuffer:1<<30});return {rate,pcm:new Float32Array(b.buffer,b.byteOffset,b.length/4)}};
 const onset=({rate,pcm},from=0)=>{for(let k=Math.max(0,Math.floor(from*rate));k<pcm.length;k++)if(Math.abs(pcm[k])>.2)return k/rate;return NaN};
 // Real-shaped clips: speech-length tones after a silent lead, so an early or late cue is audible in the samples.
 const lead=.3,len=1.123;
 const clips=story.scenes.flatMap(s=>s.turns.map((t,n)=>{
  const key=`${s.id}-${String(n+1).padStart(2,'0')}`,folder=join(dir,'clips',key);mkdirSync(folder,{recursive:true});
  const spoken=Object.values(t)[0].split(/\s+/),step=(len-lead)*1000/spoken.length;
  writeFileSync(join(folder,'words.json'),JSON.stringify(spoken.map((word,i)=>({word,startMs:Math.round(lead*1000+i*step),endMs:Math.round(lead*1000+(i+1)*step)}))));
  execFileSync('ffmpeg',['-v','error','-f','lavfi','-i',`aevalsrc=if(gt(t\\,${lead})\\,0.8*sin(2*PI*440*t)\\,0):s=${clipRate}:d=${len}`,join(folder,'audio.wav')]);
  return {clipKey:key,check:{status:'passed'},words:`clips/${key}/words.json`,audio:`clips/${key}/audio.wav`};
 }));
 writeFileSync(join(dir,'dashboard.json'),JSON.stringify({sections:[{cards:[{clips}]}]}));
 const out=join(dir,'test-only.html');execFileSync(process.execPath,[embed,storyPath,dir,out]);
 const html=readFileSync(out,'utf8'),data=JSON.parse(html.slice(html.indexOf('const DATA=')+11,html.indexOf(';\nconst $=')));
 const sourceOnset=onset(decode(join(dir,clips[0].audio)));
 for(const [i,s] of story.scenes.entries()){
  const c=data.clips[i],file=join(dir,`scene-${i}.mp3`);writeFileSync(file,Buffer.from(c.src.split(',')[1],'base64'));
  const joined=decode(file),decoded=joined.pcm.length/joined.rate;
  assert.ok(Math.abs(decoded-c.duration)<.005,`${s.id}: decoded ${decoded.toFixed(4)} s vs claimed ${c.duration.toFixed(4)} s`);
  for(const [k,start] of c.turnStarts.entries()){
   const heard=onset(joined,start+lead/2),cue=start+sourceOnset;
   assert.ok(Math.abs(heard-cue)<.005,`${s.id} turn ${k+1}: tone heard at ${heard.toFixed(4)} s, cue offset ${cue.toFixed(4)} s`);
  }
  const firstWord=c.words[0].start;assert.ok(Math.abs(onset(joined)-firstWord)<.01,`${s.id}: first word cue ${firstWord} s vs heard ${onset(joined).toFixed(4)} s`);
 }
};
test('joined cues hold for 24 kHz clips',{skip:spawnSync('ffmpeg',['-version'],{stdio:'ignore'}).status!==0,timeout:60_000},()=>checkJoinedCues(24000));
test('joined cues hold for 48 kHz clips',{skip:spawnSync('ffmpeg',['-version'],{stdio:'ignore'}).status!==0,timeout:60_000},()=>checkJoinedCues(48000));
test('generator refuses unordered scaffold cards before overwriting the author job',async()=>{
 const {writeFileSync,mkdirSync,existsSync}=await import('node:fs');
 const dir=mkdtempSync(work+'/strays-');mkdirSync(dir+'/cards');
 writeFileSync(dir+'/cards/shelf-move.md','unrelated sample card');
 assert.throws(()=>makeSpec(story,dir,voices),/Unordered card.*shelf-move\.md/);
 assert.equal(existsSync(dir+'/ORDER.json'),false,'refusal happens before overwriting metadata');
});
test('generator refuses a missing profile or invalid pitch ceiling for either voice',()=>{
 const dir=mkdtempSync(work+'/pitch-');
 for(const pitch of [undefined,0,-1,NaN,Infinity])for(const who of ['expert','asker'])assert.throws(()=>makeSpec(story,dir,{...voices,[who]:{...voices[who],pitchCeilingHz:pitch}}),/positive voice-specific pitchCeilingHz/);
 for(const who of ['expert','asker'])assert.throws(()=>makeSpec(story,dir,{...voices,[who]:{pitchCeilingHz:260}}),/installed NarrationLayer profile/);
});
test('source text cannot terminate the generated HTML source comment',()=>{
 const dir=mkdtempSync(work+'/source-comment-');
 const candidate=structuredClone(story);candidate.source='Source --> stray --!> <script> example';
 makeSpec(candidate,dir,voices);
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
