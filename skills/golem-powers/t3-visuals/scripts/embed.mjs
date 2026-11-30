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
const clips=story.scenes.map(s=>{
 const c=all.find(c=>c.clipKey===s.id+'-01');if(!c)throw Error(`missing clip ${s.id}-01`);
 if(c.check?.status!=='passed')throw Error(`${s.id}: narration not passed`);
 const raw=JSON.parse(readFileSync(safe(c.words),'utf8')),words=raw.map(w=>({word:w.word,start:w.startMs/1000,end:w.endMs/1000}));
 const script=(s.fact+' '+s.verdict).split(/\s+/);
 if(words.length!==script.length || words.some((w,i)=>norm(w.word)!==norm(script[i])))throw Error(`${s.id}: timing/script mismatch; inspect transcript, never estimate anchors`);
 const duration=Number(execFileSync('ffprobe',['-v','error','-show_entries','format=duration','-of','csv=p=0',safe(c.audio)],{encoding:'utf8'}));
 if(!Number.isFinite(duration)||duration<=0||words.some(w=>!Number.isFinite(w.start)||!Number.isFinite(w.end)||w.start<0||w.end<w.start||w.end>duration+.01))throw Error('invalid word timing');
 return {duration,words,verdictStart:words[s.fact.split(/\s+/).length].start,src:'data:audio/mpeg;base64,'+readFileSync(safe(c.audio)).toString('base64')};
});
const data={...story,clips};
writeFileSync(out,template.replace('/*__DATA__*/null',()=>JSON.stringify(data).replace(/</g,'\\u003c')));
console.log(JSON.stringify({out,scenes:clips.length,seconds:clips.reduce((a,c)=>a+c.duration,0)}));
