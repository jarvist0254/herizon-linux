const fs=require('fs'),path=require('path'),sharp=require('sharp');
const root=path.resolve(__dirname,'..');
async function main(){
 for(const stage of ['waitlist','trial-HOLD'])for(const ratio of ['story','square','wide']){
  const cell=ratio==='story'?[270,480]:ratio==='square'?[270,270]:[576,324];
  const cols=ratio==='wide'?2:4,rows=4/cols,composite=[];
  for(let i=0;i<4;i++){
   const input=await sharp(path.join(root,'source','frames',stage,`line-${ratio}-scene-${i+1}.png`)).resize(cell[0],cell[1]).toBuffer();
   composite.push({input,left:(i%cols)*cell[0],top:Math.floor(i/cols)*cell[1]});
  }
  await sharp({create:{width:cell[0]*cols,height:cell[1]*rows,channels:3,background:'#e6e6e6'}}).composite(composite).jpeg({quality:94}).toFile(path.join(root,'qa',`${stage}-${ratio}-scenes.jpg`));
 }
 console.log('Six scene review sheets generated from local rendered frames.');
}
main().catch(e=>{console.error(e);process.exitCode=1});
