const fs = require('fs');
const path = require('path');
const sharp = require('sharp');
const {spawnSync} = require('child_process');
const root = path.resolve(__dirname,'..');
const palette = {ink:'#142B43',pale:'#E9F2F8',paper:'#FFFFFF',violet:'#6957C8',slate:'#49627A',rule:'#CBDCE9'};
const dimensions = {square:[1080,1080],feed:[1080,1350],story:[1080,1920],wide:[1920,1080]};
const manifest=[];
const escape=s=>String(s).replaceAll('&','&amp;').replaceAll('<','&lt;').replaceAll('>','&gt;');
const rect=(x,y,w,h,fill,r=0)=>`<rect x="${x}" y="${y}" width="${w}" height="${h}" rx="${r}" fill="${fill}"/>`;
const text=(str,x,y,size=32,color=palette.ink,weight=400,family='Segoe UI')=>`<text x="${x}" y="${y}" font-family="${family}" font-size="${size}" font-weight="${weight}" fill="${color}">${escape(str)}</text>`;
const lines=(arr,x,y,size,leading,color=palette.ink,weight=400,family)=>arr.map((s,i)=>text(s,x,y+i*leading,size,color,weight,family)).join('');
const rule=(x,y,w)=>rect(x,y,w,2,palette.rule);
function label(str,x,y,w){return rect(x,y-30,w,43,palette.pale,8)+text(str,x+15,y,25,palette.slate,600);}
function messagePanel(x,y,w,h,kind='line',scene=0){
  let s=rect(x,y,w,h,palette.pale,22);
  const pad=32, tx=x+pad, inner=w-2*pad, font=w>750?31:29;
  if(kind.startsWith('desk')){
    s+=text(kind==='desk-pro'?'Quote draft':'Qualification draft',tx,y+54,30,palette.slate,600);
    s+=rule(tx,y+76,inner);
    s+=lines(kind==='desk-pro'?['Kitchen tap replacement','Scope ready for your review']:['Kitchen tap is leaking.','Customer requests a callback.'],tx,y+128,font,46,palette.ink,500);
    s+=text('You review before sending.',tx,y+h-37,27,palette.violet,600);
    return s;
  }
  if(scene===1){
    s+=text('Incoming call',tx,y+58,30,palette.slate,600);
    s+=lines(['You are on a job.','The call goes unanswered.'],tx,y+133,font+5,52,palette.ink,500);
    s+=text('Give the caller a way to reply.',tx,y+h-38,27,palette.slate);
    return s;
  }
  if(scene===3){
    s+=text('Owner alert',tx,y+57,30,palette.slate,600);
    s+=rule(tx,y+78,inner);
    s+=lines(['Kitchen tap leaking.','Callback requested.'],tx,y+134,font+5,51,palette.ink,500);
    s+=text('The details for your next call.',tx,y+h-38,27,palette.violet,600);
    return s;
  }
  if(h<350){
    s+=text('Example text reply',tx,y+49,27,palette.slate,600);
    s+=lines(['We missed your call.','What can we help with?'],tx,y+106,font+3,44,palette.ink,500);
    s+=text('Then an alert for the owner.',tx,y+h-34,26,palette.violet,600);
  }else{
    s+=text('Example text exchange',tx,y+53,29,palette.slate,600);
    s+=rect(tx,y+79,inner-48,141,palette.paper,15);
    s+=lines(['We missed your call.','What can we help with?'],tx+22,y+132,font,42,palette.ink,500);
    s+=rect(tx+48,y+240,inner-48,105,palette.ink,15);
    s+=text('My kitchen tap is leaking.',tx+70,y+301,font,palette.paper,500);
    if(h>430)s+=text('Details go to the owner.',tx,y+h-37,27,palette.violet,600);
  }
  return s;
}
function artwork(ratio,stage,kind='line',scene=0){
  const [w,h]=dimensions[ratio],wide=ratio==='wide',story=ratio==='story',feed=ratio==='feed';
  const wait=stage==='waitlist',desk=kind.startsWith('desk');
  const product=desk?'JE Horizon Desk':'JE Horizon Line';
  let headline=desk?(kind==='desk-pro'?['Draft the quote.','You choose to send.']:['A clearer inbox.','You’re in control.']):['A missed call.','A clear next step.'];
  let sub=desk?(kind==='desk-pro'?'Quote drafts. Owner approval.':'Lead inbox and qualification drafts.'):'Missed-call text-back for contractors.';
  if(scene===1){headline=['Hands full.','Phone ringing.'];sub='A missed call can still get a reply.';}
  if(scene===2){headline=['Give callers','a way to reply.'];sub='A text starts the conversation.';}
  if(scene===3){headline=['Get the details.','Make the call.'];sub='The owner receives a useful lead alert.';}
  const price=kind==='desk-pro'?'Pro $49/mo':'Starter $29/mo';
  const destination=desk?'cmd.jehorizon.com':'leadrescue.jehorizon.com';
  const cta=wait?'Join the waitlist':'Start a 30-day trial';
  let s=`<svg xmlns="http://www.w3.org/2000/svg" width="${w}" height="${h}" viewBox="0 0 ${w} ${h}"><title>${product} ${stage} ${ratio}</title>`;
  s+=rect(0,0,w,h,palette.paper);
  s+=rect(0,0,18,h,palette.violet);
  const m=wide?90:76,brandY=story?230:feed?105:86;
  s+=text(product,m,brandY,wide?39:35,palette.ink,600);
  s+=label(wait?'Waitlist open':'Trial offer',wide?1510:730,brandY,wide?300:274);
  if(wide){
    s+=lines(headline,m,315,93,112,palette.ink,600,'Bahnschrift');
    s+=text(sub,m,530,33,palette.slate);
    s+=messagePanel(1060,215,780,540,kind,scene);
    s+=text(price,m,714,49,palette.ink,600);
    s+=rect(m,759,390,73,palette.ink,10)+text(cta,m+26,806,30,palette.paper,600);
    s+=text(wait?'Listed launch price. No card for waitlist.':'Card required. First charge day 31 unless canceled.',m,885,26,palette.slate);
    s+=text(destination,m,980,30,palette.ink,600);
    s+=text(scene?'Illustrative demo. Timing condensed.':'Illustrative example.',1060,826,25,palette.slate);
  }else{
    const titleY=story?383:feed?250:215,ts=story?88:feed?87:79;
    s+=lines(headline,m,titleY,ts,ts+17,palette.ink,600,'Bahnschrift');
    const subY=story?619:feed?466:410;
    s+=text(sub,m,subY,story?35:32,palette.slate);
    const panelY=story?700:feed?525:463,panelH=story?520:feed?390:279;
    s+=messagePanel(m,panelY,w-2*m,panelH,kind,scene);
    const priceY=story?1358:feed?1022:815;
    s+=text(price,m,priceY,story?56:47,palette.ink,600);
    if(story){
      s+=rect(m,1409,650,79,palette.ink,10)+text(cta,m+30,1461,35,palette.paper,600);
      s+=text(destination,m,1563,34,palette.ink,600);
      s+=text(wait?'Listed launch price. No card for waitlist.':'Card required. First charge day 31',m,1625,28,palette.slate);
      if(!wait)s+=text('unless canceled.',m,1663,28,palette.slate);
      s+=text(scene?'Illustrative demo. Timing condensed.':'Illustrative example.',m,1720,27,palette.slate);
    }else{
      s+=rect(m,priceY+33,565,67,palette.ink,9)+text(cta,m+23,priceY+77,29,palette.paper,600);
      s+=text(destination,m,priceY+148,29,palette.ink,600);
      if(wait)s+=text('Listed launch price. No card for waitlist.',m,priceY+193,26,palette.slate);
      else s+=text('Card required. Charge day 31 unless canceled.',m,priceY+193,26,palette.slate);
      s+=text(scene?'Illustrative demo. Timing condensed.':'Illustrative example.',m,h-24,27,palette.slate);
    }
  }
  return s+'</svg>';
}
async function save(ratio,stage,kind='line',scene=0){
  const bucket=stage==='waitlist'?'waitlist':'trial-HOLD';
  const name=`${kind}-${ratio}${scene?'-scene-'+scene:''}`;
  const folder=scene?path.join(root,'source','frames',bucket):path.join(root,bucket);
  fs.mkdirSync(folder,{recursive:true});
  const svg=artwork(ratio,stage,kind,scene),svgFile=path.join(folder,name+'.svg');
  fs.writeFileSync(svgFile,svg);
  const target=path.join(folder,name+'.png');
  await sharp(Buffer.from(svg)).png().toFile(target);
  if(!scene){
    const jpg=path.join(folder,name+'.jpg');
    await sharp(Buffer.from(svg)).jpeg({quality:95,chromaSubsampling:'4:4:4'}).toFile(jpg);
    const [w,h]=dimensions[ratio];
    manifest.push({file:path.relative(root,jpg).replaceAll('\\','/'),width:w,height:h,stage,kind,source:path.relative(root,svgFile).replaceAll('\\','/'),status:stage==='trial'?'HOLD_FOR_LAUNCH':'WAITLIST_REVIEW'});
  }
}
async function main(){
 for(const stage of ['waitlist','trial']){
  for(const ratio of Object.keys(dimensions))await save(ratio,stage);
  if(stage==='waitlist')for(const kind of ['desk-starter','desk-pro'])await save('feed',stage,kind);
  for(const ratio of ['story','square','wide'])for(const scene of [1,2,3,4])await save(ratio,stage,'line',scene);
 }
 fs.writeFileSync(path.join(root,'asset-manifest.json'),JSON.stringify(manifest,null,2));
 console.log(JSON.stringify({staticExports:manifest.length,sceneFrames:24}));
}
main().catch(e=>{console.error(e);process.exit(1)});
