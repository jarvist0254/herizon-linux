const fs=require('fs'),path=require('path'),assert=require('assert');
const {chromium}=require('playwright');
const root=path.resolve(__dirname,'..');
async function main(){
 const browser=await chromium.launch({headless:true,channel:'chrome'});
 const context=await browser.newContext();
 await context.route('**/*',r=>r.abort());
 const page=await context.newPage();
 const manifest=JSON.parse(fs.readFileSync(path.join(root,'asset-manifest.json')));
 const files=manifest.filter(x=>x.source).map(x=>x.source);
 for(const stage of ['waitlist','trial-HOLD']){
  const dir=path.join(root,'source','frames',stage);
  for(const file of fs.readdirSync(dir).filter(x=>x.endsWith('.svg')))files.push(path.relative(root,path.join(dir,file)));
 }
 const checks=[];
 for(const file of [...new Set(files)]){
  await page.setContent(fs.readFileSync(path.join(root,file),'utf8'));
  const measured=await page.evaluate(()=>{
   const svg=document.querySelector('svg'),v=svg.viewBox.baseVal;
   const boxes=[...svg.querySelectorAll('text')].map(t=>{const b=t.getBBox();return {text:t.textContent,x:b.x,y:b.y,w:b.width,h:b.height};});
   const outside=boxes.filter(b=>b.x<0||b.y<0||b.x+b.w>v.width+1||b.y+b.h>v.height+1);
   const collisions=[];
   for(let i=0;i<boxes.length;i++)for(let j=i+1;j<boxes.length;j++){
    const a=boxes[i],b=boxes[j];
    if(Math.min(a.x+a.w,b.x+b.w)-Math.max(a.x,b.x)>2&&Math.min(a.y+a.h,b.y+b.h)-Math.max(a.y,b.y)>2)collisions.push([a.text,b.text]);
   }
   return {text_nodes:boxes.length,outside,collisions};
  });
  checks.push({file,...measured,pass:!measured.outside.length&&!measured.collisions.length});
 }
 fs.writeFileSync(path.join(root,'qa','layout-checks.json'),JSON.stringify({checked_at:new Date().toISOString(),method:'Offline Chromium SVG text bounds; no external requests permitted.',checks},null,2));
 await browser.close();
 const failures=checks.filter(x=>!x.pass);
 console.log(JSON.stringify({checked:checks.length,failures}));
 assert.equal(failures.length,0,'See qa/layout-checks.json');
}
main().catch(e=>{console.error(e);process.exitCode=1});
