import assert from 'node:assert/strict';
import { writeFileSync } from 'node:fs';
import { openPage } from './browser.mjs';
const [,,file,report]=process.argv, session=await openPage(file),{page,errors}=session;
const receipt={kind:'real-unmuted-DOM-boundary-playback',rule:'Every visible stage slot stays identical across the handoff before the next word cue.',transitions:[],keyboard:[],failures:[],limitations:'DOM sampled around actual playback paints; audible pronunciation and native screen-reader quality require a listener.'};
try{
 await page.evaluate(()=>{
  const fingerprint=()=>[...document.querySelectorAll('#stage, #stage *')].filter(e=>{
   for(let a=e;a&&a.id!=='stage';a=a.parentElement){const s=getComputedStyle(a);if(s.display==='none'||s.visibility==='hidden'||+s.opacity===0)return false}
   return e.getClientRects().length;
  }).map(e=>{const s=getComputedStyle(e),r=e.getBoundingClientRect();return {element:e.id||e.tagName,text:e.children.length?'':e.textContent,opacity:s.opacity,transform:s.transform,inert:e.inert,tabIndex:e.tabIndex,rect:[r.x,r.y,r.width,r.height].map(n=>Math.round(n*10)/10)}});
  const original=window.paint;if(typeof original!=='function')throw Error('template must expose paint for boundary observation');
  let previous=0;window.__boundaryAudit=[];
  window.paint=function(i,t){
   const before=i!==previous?fingerprint():null,from=previous;
   original(i,t);previous=i;
   if(before){const entry={from,to:i,time:t,before,after:fingerprint()};window.__boundaryAudit.push(entry);requestAnimationFrame(()=>{entry.firstFrame=fingerprint()})}
  };
 });
 const clips=await page.evaluate(()=>__explainer.clips.map(c=>c.duration));
 assert.deepEqual(await page.evaluate(()=>__explainer.missing??[]),[],'missing phrase cues');
 await page.click('#play');
 for(let i=0;i<clips.length;i++)await page.waitForFunction(i=>{const s=__explainer.status();return s.index>i||(s.index===i&&!s.playing&&s.time>=__explainer.clips[i].duration-.1)},i,{timeout:(clips[i]+10)*1000});
 const played=await page.evaluate(()=>({status:__explainer.status(),boundaries:__boundaryAudit,missing:__explainer.missing??[]}));
 assert.equal(played.status.muted,false);assert.deepEqual(played.missing,[]);
 receipt.transitions=played.boundaries;assert.equal(receipt.transitions.length,clips.length-1);
 for(const b of receipt.transitions){assert.deepEqual(b.after,b.before,`DOM handoff ${b.from+1}→${b.to+1}`);assert.deepEqual(b.firstFrame,b.before,`first rendered frame ${b.to+1}`);b.result='PASS'}
 await page.focus('#timeline');await page.keyboard.press('Home');assert.equal(await page.inputValue('#timeline'),'0');await page.keyboard.press('ArrowRight');assert.equal(await page.inputValue('#timeline'),'2');receipt.keyboard.push('timeline Home/ArrowRight');
 await page.click('#station');assert.equal(await page.locator('#detail').evaluate(e=>e.open),true);await page.keyboard.press('Escape');assert.equal(await page.locator('#detail').evaluate(e=>e.open),false);receipt.keyboard.push('inspect/Escape');
 assert.deepEqual(errors,[]);
}catch(e){receipt.failures.push(e.message);process.exitCode=1}
finally{if(report)writeFileSync(report,JSON.stringify(receipt,null,2));console.log(JSON.stringify({transitions:receipt.transitions.map(b=>({from:b.from,to:b.to,result:b.result??'FAIL'})),failures:receipt.failures},null,2));await session.close()}
