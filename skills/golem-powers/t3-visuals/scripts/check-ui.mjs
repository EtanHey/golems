import { writeFileSync } from 'node:fs';
import { openPage } from './browser.mjs';
const [,,file,report]=process.argv;const session=await openPage(file);const {page,errors}=session;
const receipt={kind:'sampled-browser-layout',samples:0,contrastSamples:0,minContrast:Infinity,failures:[],limitations:'Samples scene start, first word, animation midpoint/end, each turn start and clip end; screenshots and human inspection still required. Images, gradients and pseudo-element text are refused for manual contrast review.'};
try{
 for(const width of [390,728,1100])for(const colorScheme of ['light','dark'])for(const reducedMotion of ['no-preference','reduce']){
  await page.setViewportSize({width,height:900});await page.emulateMedia({colorScheme,reducedMotion});
  const clips=await page.evaluate(()=>__explainer.clips.map(c=>({duration:c.duration,cue:c.words[0].start,turns:c.turnStarts})));
  for(let i=0;i<clips.length;i++)for(const t of [...new Set([0,clips[i].cue+.001,clips[i].cue+.225,clips[i].cue+.45,...clips[i].turns,clips[i].duration])]){
   await page.evaluate(([i,t])=>__explainer.seek(i,t),[i,t]);
   const scoreContrast=await page.evaluate(([i,t])=>!__explainer.busy(i,t),[i,t]);
   const r=await page.evaluate(scoreContrast=>{
    const failures=[],boxes=[];let min=Infinity;
    const rgba=s=>{const m=s.match(/[\d.]+/g)?.map(Number);if(!m||m.length<3)throw Error('unsupported colour '+s);return [...m.slice(0,3),m[3]??1]};
    const over=(a,b)=>{const alpha=a[3]+b[3]*(1-a[3]);return [...a.slice(0,3).map((v,i)=>alpha?(v*a[3]+b[i]*b[3]*(1-a[3]))/alpha:0),alpha]};
    const lum=c=>c.slice(0,3).map(v=>{v/=255;return v<=.04045?v/12.92:((v+.055)/1.055)**2.4}).reduce((v,n,i)=>v+n*[.2126,.7152,.0722][i],0);
    const walk=document.createTreeWalker(document.body,NodeFilter.SHOW_TEXT);
    while(walk.nextNode()){
     const n=walk.currentNode,e=n.parentElement;if(!n.textContent.trim()||e.closest('script,style'))continue;
     const ancestors=[];let hidden=false;for(let a=e;a;a=a.parentElement){const s=getComputedStyle(a);if(s.display==='none'||s.visibility==='hidden'||+s.opacity===0)hidden=true;ancestors.push(a)}
     if(hidden||!e.getClientRects().length)continue;
     const s=getComputedStyle(e),id=e.id||e.tagName;
     if(parseFloat(s.fontSize)<12)failures.push('font <12: '+id);
     if(e.scrollWidth>e.clientWidth+1)failures.push('overflow: '+id);
     let bg=[0,0,0,0],fg=rgba(s.color);
     for(const a of ancestors){const cs=getComputedStyle(a);if(cs.backgroundImage!=='none'||cs.filter!=='none'||cs.mixBlendMode!=='normal')failures.push('manual background required: '+id);const layer=rgba(cs.backgroundColor);fg=over(fg,layer);bg=over(bg,layer);fg[3]*=+cs.opacity;bg[3]*=+cs.opacity;for(const pseudo of ['::before','::after']){const content=getComputedStyle(a,pseudo).content;if(!['none','normal','""'].includes(content))failures.push('manual pseudo-element review required: '+id)}}
     const l=[lum(over(fg,[255,255,255,1])),lum(over(bg,[255,255,255,1]))].sort((a,b)=>a-b),ratio=(l[1]+.05)/(l[0]+.05);if(scoreContrast)min=Math.min(min,ratio);if(scoreContrast&&ratio<4.5)failures.push('contrast '+ratio.toFixed(2)+': '+id);
     const range=document.createRange();range.selectNodeContents(n);
     for(const r of range.getClientRects()){
      if(r.width<=0||r.height<=0)continue;
      if(r.left<0||r.right>innerWidth+1)failures.push('text outside viewport: '+id);
      boxes.push({id,x:r.left,y:r.top,right:r.right,bottom:r.bottom});
      for(const a of ancestors){const cs=getComputedStyle(a),b=a.getBoundingClientRect();if((cs.overflowX==='hidden'||cs.overflow==='hidden')&&(r.left<b.left-1||r.right>b.right+1||r.top<b.top-1||r.bottom>b.bottom+1))failures.push('clipped: '+id)}
     }
    }
    for(let i=0;i<boxes.length;i++)for(let j=i+1;j<boxes.length;j++){const a=boxes[i],b=boxes[j];if(Math.min(a.right,b.right)-Math.max(a.x,b.x)>1&&Math.min(a.bottom,b.bottom)-Math.max(a.y,b.y)>1)failures.push('text overlap: '+a.id+'/'+b.id)}
    if(!boxes.length)failures.push('no visible text to verify');
    if(document.documentElement.scrollWidth>innerWidth)failures.push('page overflow');
    return {min:scoreContrast?min:null,failures};
   },scoreContrast);
   receipt.samples++;if(scoreContrast){receipt.contrastSamples++;receipt.minContrast=Math.min(receipt.minContrast,r.min)}receipt.failures.push(...r.failures.map(f=>`${width}/${colorScheme}/${reducedMotion}/s${i}@${t}: ${f}`));
  }
 }
 receipt.failures.push(...errors);console.log(JSON.stringify(receipt,null,2));if(report)writeFileSync(report,JSON.stringify(receipt,null,2));if(receipt.failures.length)process.exitCode=1;
}finally{await session.close()}
