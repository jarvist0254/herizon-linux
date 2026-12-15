const fs=require('fs'),path=require('path'),{spawnSync}=require('child_process');
const root=path.resolve(__dirname,'..');
const manifest=JSON.parse(fs.readFileSync(path.join(root,'asset-manifest.json')));
const sizes={story:[1080,1920],square:[1080,1080],wide:[1920,1080]};
for(const stage of ['waitlist','trial-HOLD'])for(const ratio of Object.keys(sizes))for(const seconds of [15,6]){
 const scenes=seconds===15?[[1,3],[2,4.5],[3,4],[4,3.5]]:[[2,3],[4,3]];
 const filelist=path.join(root,'source',`${stage}-${ratio}-${seconds}s.ffconcat`);
 let body='ffconcat version 1.0\n';
 for(const [scene,duration] of scenes){body+=`file '${path.join(root,'source','frames',stage,`line-${ratio}-scene-${scene}.png`).replaceAll('\\','/')}'\nduration ${duration}\n`;}
 body+=`file '${path.join(root,'source','frames',stage,`line-${ratio}-scene-4.png`).replaceAll('\\','/')}'\n`;
 fs.writeFileSync(filelist,body);
 const filename=`line-${ratio}-${seconds}s.mp4`,target=path.join(root,stage,filename);
 const r=spawnSync('ffmpeg',['-hide_banner','-loglevel','error','-y','-safe','0','-f','concat','-i',filelist,'-an','-vf','fps=24,format=yuv420p','-t',String(seconds),'-c:v','libx264','-threads','2','-preset','fast','-crf','18','-movflags','+faststart',target],{encoding:'utf8'});
 if(r.status!==0)throw new Error(r.stderr||'ffmpeg failed');
 const captions=seconds===15?[
 ['00:00:00,000','00:00:03,000','Hands full. Phone ringing.\nA missed call can still get a reply.'],
 ['00:00:03,000','00:00:07,500','Give callers a way to reply.\nExample: We missed your call. What can we help with?'],
 ['00:00:07,500','00:00:11,500','Get the details. Make the call.\nThe owner receives a useful lead alert.'],
 ['00:00:11,500','00:00:15,000',stage==='waitlist'?'JE Horizon Line. Starter $29/month.\nJoin the waitlist. No card for waitlist.':'JE Horizon Line. Starter $29/month.\n30-day trial. Card required. Charge day 31 unless canceled.']
 ]:[['00:00:00,000','00:00:03,000','Missed-call text-back for contractors.\nIllustrative demo; timing condensed.'],['00:00:03,000','00:00:06,000',stage==='waitlist'?'JE Horizon Line. Starter $29/month.\nJoin the waitlist.':'JE Horizon Line. Starter $29/month.\nCard required. Charge day 31 unless canceled.']];
 fs.writeFileSync(path.join(root,stage,filename.replace('.mp4','.srt')),captions.map((c,i)=>`${i+1}\n${c[0]} --> ${c[1]}\n${c[2]}\n`).join('\n'));
 manifest.push({file:`${stage}/${filename}`,width:sizes[ratio][0],height:sizes[ratio][1],duration:seconds,fps:24,audio:'intentionally silent',stage:stage==='waitlist'?'waitlist':'trial',kind:'line',status:stage==='waitlist'?'WAITLIST_REVIEW':'HOLD_FOR_LAUNCH'});
 console.log(`${stage}/${filename}`);
}
fs.writeFileSync(path.join(root,'asset-manifest.json'),JSON.stringify(manifest,null,2));
