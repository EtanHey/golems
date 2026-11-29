import { resolve } from 'node:path';
import { pathToFileURL } from 'node:url';
// Set PLAYWRIGHT_MODULE to the installed playwright/index.mjs entry file if this skill is used outside a node workspace.
export async function openPage(file) {
  const mod=process.env.PLAYWRIGHT_MODULE;
  const {chromium}=await import(mod?pathToFileURL(resolve(mod)).href:'playwright');
  const browser=await chromium.connectOverCDP('http://127.0.0.1:9333');
  const context=browser.contexts()[0];if(!context)throw Error('agent-browser context missing');
  const page=await context.newPage(),errors=[];
  page.on('pageerror',e=>errors.push(e.message));page.on('console',m=>{if(m.type()==='error')errors.push(m.text())});
  await page.goto(pathToFileURL(resolve(file)).href);await page.waitForFunction(()=>window.__explainer);
  return {page,errors,close:async()=>{await page.close();await browser.close()}};
}
