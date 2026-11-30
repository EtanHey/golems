import { readFileSync, writeFileSync } from 'node:fs';
import { resolve, join } from 'node:path';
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
const probe=file=>Number(execFileSync('ffprobe',['-v','error','-show_entries','format=duration','-of','csv=p=0',file],{encoding:'utf8'}));
const clips=story.scenes.map(s=>{
 // One passed clip per conversation turn, keyed <scene>-01, -02, ... in turn order.
 const turns=s.turns.map((t,n)=>{
  const key=`${s.id}-${String(n+1).padStart(2,'0')}`,c=all.find(c=>c.clipKey===key);if(!c)throw Error(`missing clip ${key}`);
  if(c.check?.status!=='passed')throw Error(`${key}: narration not passed`);
  const raw=JSON.parse(readFileSync(safe(c.words),'utf8')),words=raw.map(w=>({word:w.word,start:w.startMs/1000,end:w.endMs/1000}));
  const script=Object.values(t)[0].split(/\s+/);
  if(words.length!==script.length || words.some((w,i)=>norm(w.word)!==norm(script[i])))throw Error(`${key}: timing/script mismatch; inspect transcript, never estimate anchors`);
  const duration=probe(safe(c.audio));
  if(!Number.isFinite(duration)||duration<=0||words.some(w=>!Number.isFinite(w.start)||!Number.isFinite(w.end)||w.start<0||w.end<w.start||w.end>duration+.01))throw Error(`${key}: invalid word timing`);
  return {audio:safe(c.audio),duration,words};
 });
 // Join the turns into one scene track; each turn's words shift by the measured length of the turns before it.
 let offset=0;const words=[],turnStarts=[];
 for(const t of turns){turnStarts.push(offset);for(const w of t.words)words.push({word:w.word,start:w.start+offset,end:w.end+offset});offset+=t.duration}
 const joined=execFileSync('ffmpeg',['-v','error',...turns.flatMap(t=>['-i',t.audio]),'-filter_complex',`${turns.map((_,i)=>`[${i}:a]`).join('')}concat=n=${turns.length}:v=0:a=1`,'-c:a','libmp3lame','-b:a','128k','-f','mp3','pipe:1'],{maxBuffer:1<<30});
 // The concat filter keeps every decoded sample, so the scene lasts the sum of its measured turns.
 return {duration:offset,words,turnStarts,src:'data:audio/mpeg;base64,'+joined.toString('base64')};
});
const data={...story,clips};
writeFileSync(out,template.replace('/*__DATA__*/null',()=>JSON.stringify(data).replace(/</g,'\\u003c')));
console.log(JSON.stringify({out,scenes:clips.length,turns:story.scenes.reduce((a,s)=>a+s.turns.length,0),seconds:clips.reduce((a,c)=>a+c.duration,0)}));
