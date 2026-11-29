import assert from 'node:assert/strict';
import { writeFileSync } from 'node:fs';
import { openPage } from './browser.mjs';
const [,,file,report]=process.argv;const session=await openPage(file);const {page,errors}=session;
const receipt={kind:'real-unmuted-browser-playback',transitions:[],keyboard:[],limitations:'Browser media playback and DOM continuity measured; audible pronunciation and visual taste require a listener.'};
try{
 const clips=await page.evaluate(()=>__explainer.clips.map(c=>c.duration));
 // Compare the rendered stage as well as the pure state. Captions deliberately change with spoken words.
 for(let i=0;i<clips.length-1;i++){
  await page.evaluate(([i,d])=>__explainer.seek(i,d),[i,clips[i]]);const end=await page.evaluate(()=>__explainer.fingerprint());
  await page.evaluate(i=>__explainer.seek(i+1,0),i);const start=await page.evaluate(()=>__explainer.fingerprint());assert.deepEqual(start,end,`rendered boundary ${i}`);
 }
 await page.evaluate(()=>__explainer.seek(0,0));await page.click('#play');
 // One bounded wait per scene; no simulated clock, playbackRate change or muted media.
 for(let i=0;i<clips.length;i++)await page.waitForFunction(i=>{const s=__explainer.status();return s.index>i||(s.index===i&&!s.playing&&s.time>=__explainer.clips[i].duration-.1)},i,{timeout:(clips[i]+10)*1000});
 const state=await page.evaluate(()=>({status:__explainer.status(),boundaries:__explainer.boundaries}));assert.equal(state.status.muted,false);assert.equal(state.boundaries.length,clips.length-1);
 for(const b of state.boundaries){assert.deepEqual(b.start,b.end);receipt.transitions.push({scene:b.i+1,result:'PASS'})}
 await page.focus('#timeline');await page.keyboard.press('Home');assert.equal(await page.inputValue('#timeline'),'0');await page.keyboard.press('ArrowRight');assert.equal(await page.inputValue('#timeline'),'2');receipt.keyboard.push('timeline Home/ArrowRight');
 await page.click('#station');assert.equal(await page.locator('#detail').evaluate(e=>e.open),true);await page.keyboard.press('Escape');assert.equal(await page.locator('#detail').evaluate(e=>e.open),false);receipt.keyboard.push('inspect/Escape');
 assert.deepEqual(errors,[]);console.log(JSON.stringify(receipt,null,2));if(report)writeFileSync(report,JSON.stringify(receipt,null,2));
}finally{await session.close()}
