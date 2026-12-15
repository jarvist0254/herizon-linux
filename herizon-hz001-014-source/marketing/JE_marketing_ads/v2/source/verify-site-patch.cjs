const fs=require('fs'),path=require('path'),crypto=require('crypto'),assert=require('assert'),vm=require('vm');
const {chromium}=require('playwright');
const ts=require('E:/Lead_rescue/contractor-command-center/node_modules/typescript/lib/typescript.js');
const base='E:/JE_marketing_review/site-patch';
const hash=file=>crypto.createHash('sha256').update(fs.readFileSync(file)).digest('hex');
async function main(){
 const report={checked_at:new Date().toISOString(),scope:'Isolated copies only. No deployment, checkout or form submission.',sources:[],syntax:[],previews:[]};
 for(const row of JSON.parse(fs.readFileSync(path.join(base,'source-manifest.json')))){
  const staged=path.join(base,'files',row.relative);
  assert.equal(hash(row.source),row.source_sha256,'Concurrent source change: '+row.source);
  assert.equal(hash(staged),row.staged_sha256,'Staged hash mismatch');
  report.sources.push({source:row.source,original_unchanged:true,staged_hash_matches:true});
  const content=fs.readFileSync(staged,'utf8');
  if(staged.endsWith('.tsx')){
   const parsed=ts.createSourceFile(staged,content,ts.ScriptTarget.Latest,true,ts.ScriptKind.TSX);
   assert.equal(parsed.parseDiagnostics.length,0,JSON.stringify(parsed.parseDiagnostics));
   report.syntax.push({file:row.relative,tsx_parse:true,full_app_build:'NOT_RUN'});
  }else if(staged.endsWith('index.html')){
   let json=0,js=0;
   for(const m of content.matchAll(/<script\b([^>]*)>([\s\S]*?)<\/script>/gi)){
    if(m[1].includes('application/ld+json')){JSON.parse(m[2]);json++;}
    else if(m[2].trim()){new vm.Script(m[2]);js++;}
   }
   report.syntax.push({file:row.relative,json_ld_blocks:json,inline_js_blocks:js,pass:true});
   for(const forbidden of ['express invitation under TCPA','No grey areas.','texts back in 41s','~60s','CCC Starter'])assert(!content.includes(forbidden),forbidden);
  }
 }
 const browser=await chromium.launch({headless:true,channel:'chrome'});
 const context=await browser.newContext();
 const html=fs.readFileSync(path.join(base,'files/landing-deploy/index.html'),'utf8');
 // Serve the staged document from memory; block all network traffic and account events.
 await context.route('**/*',route=>route.request().url()==='https://je-preview.invalid/'?route.fulfill({status:200,contentType:'text/html',body:html}):route.abort());
 const page=await context.newPage();
 fs.mkdirSync(path.join(base,'qa'),{recursive:true});
 for(const width of [390,1440]){
  await page.setViewportSize({width,height:900});
  await page.goto('https://je-preview.invalid/');
  const measured=await page.evaluate(()=>({viewport:innerWidth,document:document.documentElement.scrollWidth,brand:document.querySelector('.brand').textContent.trim()}));
  const screenshot=path.join(base,'qa',`line-${width}.png`);
  await page.screenshot({path:screenshot,fullPage:false});
  report.previews.push({...measured,screenshot,horizontal_overflow:measured.document>measured.viewport});
 }
 await browser.close();
 fs.writeFileSync(path.join(base,'qa','verification.json'),JSON.stringify(report,null,2));
 console.log(JSON.stringify(report));
 assert(report.previews.every(x=>!x.horizontal_overflow),'Horizontal overflow in local preview');
}
main().catch(e=>{console.error(e);process.exitCode=1});
