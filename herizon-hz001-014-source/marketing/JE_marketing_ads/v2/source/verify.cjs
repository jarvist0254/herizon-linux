const fs=require('fs'),path=require('path'),assert=require('assert'),sharp=require('sharp'),{spawnSync}=require('child_process');
const {metrics}=require('./measure.cjs');
const root=path.resolve(__dirname,'..');
async function main(){
 const report={checked_at:new Date().toISOString(),copy:[],media:[],economics:[],readiness:null};
 const copy=JSON.parse(fs.readFileSync(path.join(root,'ad-copy.json')));
 for(const stage of ['waitlist','trial_HOLD'])for(const [field,limit] of [['headlines',30],['descriptions',90]])for(const str of copy[stage][field]){
  assert(str.length<=limit,`${stage} ${field} exceeds ${limit}: ${str}`);
  report.copy.push({stage,field,characters:str.length,limit,pass:true,text:str});
 }
 assert.equal(copy.desk_waitlist.starter.price_monthly_usd,29);
 assert.equal(copy.desk_waitlist.pro.price_monthly_usd,49);
 const manifest=JSON.parse(fs.readFileSync(path.join(root,'asset-manifest.json')));
 assert.equal(manifest.length,22);
 assert.equal(new Set(manifest.map(x=>x.file)).size,22);
 for(const item of manifest){
  const file=path.join(root,item.file);assert(fs.existsSync(file),item.file);
  if(item.file.endsWith('.mp4')){
   const result=spawnSync('ffprobe',['-v','error','-show_streams','-show_format','-of','json',file],{encoding:'utf8'});assert.equal(result.status,0,result.stderr);
   const probe=JSON.parse(result.stdout),stream=probe.streams.find(s=>s.codec_type==='video');
   assert.equal(stream.width,item.width);assert.equal(stream.height,item.height);assert.equal(stream.r_frame_rate,'24/1');
   assert(Math.abs(+probe.format.duration-item.duration)<0.06,'Duration mismatch');
   assert.equal(probe.streams.filter(s=>s.codec_type==='audio').length,0,'Silent export has unexpected audio');
   const decode=spawnSync('ffmpeg',['-v','error','-threads','2','-i',file,'-f','null','-'],{encoding:'utf8'});assert.equal(decode.status,0,decode.stderr);assert.equal(decode.stderr.trim(),'');
   const captionFile=file.replace('.mp4','.srt');assert(fs.existsSync(captionFile));
   const captions=fs.readFileSync(captionFile,'utf8');
   const seconds=s=>{const [h,m,rest]=s.split(':');return Number(h)*3600+Number(m)*60+Number(rest.replace(',','.'));};
   const cues=[...captions.matchAll(/(\d{2}:\d{2}:\d{2},\d{3}) --> (\d{2}:\d{2}:\d{2},\d{3})\r?\n([^\n]+)/g)].map(m=>({start:seconds(m[1]),end:seconds(m[2])}));
   assert.equal(cues.length,item.duration===15?4:2);assert.equal(cues[0].start,0);assert.equal(cues.at(-1).end,item.duration);
   for(let i=0;i<cues.length;i++){assert(cues[i].end>cues[i].start);if(i)assert.equal(cues[i-1].end,cues[i].start);}
   if(item.stage==='trial')assert(captions.includes('Card required.'));
   report.media.push({...item,full_decode_pass:true,caption_timeline_pass:true});
  }else{
   const meta=await sharp(file).metadata();assert.equal(meta.width,item.width);assert.equal(meta.height,item.height);
   const svg=fs.readFileSync(path.join(root,item.source),'utf8');assert(svg.includes('Illustrative example.'));
   assert(svg.includes(item.stage==='waitlist'?'Waitlist open':'Trial offer'));
   if(item.kind==='desk-pro'){assert(svg.includes('Pro $49/mo'));assert(!svg.includes('Starter $29/mo'));}
   report.media.push({...item,dimensions_pass:true});
  }
 }
 const make=o=>metrics({cohort:'fixture',channel:'test',spend_usd:80,clicks:40,qualified_trials:4,activated_trials:2,first_paid_customers:1,paid_cohort_mature:'true',...o});
 assert.equal(make({}).trial_cpa,20);assert.equal(make({}).observed_paid_cac,80);
 assert.equal(make({qualified_trials:0,first_paid_customers:0}).trial_cpa,null);
 assert.equal(make({paid_cohort_mature:'false'}).observed_paid_cac,null);
 assert.equal(make({qualified_trials:0,first_paid_customers:0}).review,'PAUSE_EXPANSION_DIAGNOSE');
 assert.throws(()=>make({spend_usd:-1}));
 report.economics=['trial CPA denominator','paid CAC denominator','zero denominator stays null','immature cohort stays unscored','zero-trial spend trigger','negative input rejected'].map(name=>({name,pass:true}));
 const readiness=JSON.parse(fs.readFileSync(path.join(root,'LAUNCH_READINESS.json')));
 assert.equal(readiness.paid_launch,false);
 report.readiness={paid_launch:false,open_gates:Object.entries(readiness.gates).filter(([k,v])=>!v.pass).map(([k,v])=>({gate:k,state:v.state}))};
 report.verdict='LOCAL_PACKAGE_CHECKS_PASS; PAID_LAUNCH_BLOCKED';
 fs.writeFileSync(path.join(root,'qa','verification.json'),JSON.stringify(report,null,2));
 console.log(JSON.stringify({copy_checks:report.copy.length,media_checks:report.media.length,economic_checks:report.economics.length,verdict:report.verdict}));
}
main().catch(e=>{console.error(e);process.exit(1)});
