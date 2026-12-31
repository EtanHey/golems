import { readFileSync, writeFileSync, mkdirSync } from 'node:fs';
import { resolve, join, dirname, basename } from 'node:path';
import { execFileSync } from 'node:child_process';
import { validate } from './make-spec.mjs';
const [,,storyFile,publishDir,out,templateFile]=process.argv;
const story=validate(JSON.parse(readFileSync(storyFile,'utf8'))), root=resolve(publishDir);
const template=readFileSync(templateFile??new URL('../templates/explainer.html',import.meta.url),'utf8');
if(!template.includes('/*__DATA__*/null'))throw Error('missing explainer data marker');
const manifest=JSON.parse(readFileSync(join(root,'dashboard.json'),'utf8'));
// Consume the plugin's validated public format, never its private synth job internals.
const all=manifest.sections.flatMap(s=>s.cards).flatMap(c=>c.clips);
const safe=p=>{const f=resolve(root,p);if(!f.startsWith(root+'/'))throw Error('clip path escapes publish folder');return f};
const norm=s=>s.toLowerCase().replace(/[^a-z0-9]/g,'');
// Durations come from decoded samples (gapless headers applied), never container metadata.
const rateOf=file=>Number(execFileSync('ffprobe',['-v','error','-select_streams','a:0','-show_entries','stream=sample_rate','-of','csv=p=0',file],{encoding:'utf8'}));
const decodedSeconds=file=>{const rate=rateOf(file);return execFileSync('ffmpeg',['-v','error','-i',file,'-f','f32le','-ac','1','pipe:1'],{maxBuffer:1<<30}).length/4/rate};
// Joined scene tracks go to a seekable file in the caller's work folder, so the encoder writes its gapless header.
const audioDir=join(dirname(resolve(out)),basename(out)+'.audio');mkdirSync(audioDir,{recursive:true});
const clips=story.scenes.map(s=>{
 // One passed clip per conversation turn, keyed <scene>-01, -02, ... in turn order.
 const turns=s.turns.map((t,n)=>{
  const key=`${s.id}-${String(n+1).padStart(2,'0')}`,c=all.find(c=>c.clipKey===key);if(!c)throw Error(`missing clip ${key}`);
  if(c.check?.status!=='passed')throw Error(`${key}: narration not passed`);
  const raw=JSON.parse(readFileSync(safe(c.words),'utf8')),words=raw.map(w=>({word:w.word,start:w.startMs/1000,end:w.endMs/1000}));
  const script=Object.values(t)[0].split(/\s+/);
  if(words.length!==script.length || words.some((w,i)=>norm(w.word)!==norm(script[i])))throw Error(`${key}: timing/script mismatch; inspect transcript, never estimate anchors`);
  const duration=decodedSeconds(safe(c.audio));
  if(!Number.isFinite(duration)||duration<=0||words.some(w=>!Number.isFinite(w.start)||!Number.isFinite(w.end)||w.start<0||w.end<w.start||w.end>duration+.01))throw Error(`${key}: invalid word timing`);
  return {audio:safe(c.audio),duration,words};
 });
 // Join the turns into one scene track; each turn's words shift by the measured length of the turns before it.
 let offset=0;const words=[],turnStarts=[];
 for(const t of turns){turnStarts.push(offset);for(const w of t.words)words.push({word:w.word,start:w.start+offset,end:w.end+offset});offset+=t.duration}
 // ffmpeg 9.1 writes a wrong start delay into MP3 files of 24 kHz and below, which moves every cue by 22 ms.
 const rate=48000,track=join(audioDir,s.id+'.mp3');
 const inputs=turns.map((_,i)=>`[${i}:a]aformat=sample_rates=${rate}:channel_layouts=mono[a${i}]`).join(';');
 execFileSync('ffmpeg',['-v','error','-y',...turns.flatMap(t=>['-i',t.audio]),'-filter_complex',`${inputs};${turns.map((_,i)=>`[a${i}]`).join('')}concat=n=${turns.length}:v=0:a=1`,'-c:a','libmp3lame','-b:a','128k','-write_xing','1',track]);
 // The concat filter keeps every decoded sample; refuse a track whose decoded length drifts from its cues.
 const duration=decodedSeconds(track);
 if(Math.abs(duration-offset)>.005)throw Error(`${s.id}: joined track decodes to ${duration.toFixed(3)} s but its turns sum to ${offset.toFixed(3)} s; cues would drift`);
 return {duration,words,turnStarts,src:'data:audio/mpeg;base64,'+readFileSync(track).toString('base64')};
});
const data={...story,clips};
writeFileSync(out,template.replace('/*__DATA__*/null',()=>JSON.stringify(data).replace(/</g,'\\u003c')));
console.log(JSON.stringify({out,scenes:clips.length,turns:story.scenes.reduce((a,s)=>a+s.turns.length,0),seconds:clips.reduce((a,c)=>a+c.duration,0)}));
