const fs=require('fs');
function metrics(r){
 for(const k of ['spend_usd','clicks','qualified_trials','activated_trials','first_paid_customers'])if(!Number.isFinite(+r[k])||+r[k]<0)throw Error('Invalid nonnegative number: '+k);
 const divide=(a,b)=>b>0?a/b:null;
 const mature=String(r.paid_cohort_mature).toLowerCase()==='true';
 return {cohort:r.cohort,channel:r.channel,spend_usd:+r.spend_usd,qualified_trials:+r.qualified_trials,first_paid_customers:+r.first_paid_customers,paid_cohort_mature:mature,cpc:divide(+r.spend_usd,+r.clicks),trial_cpa:divide(+r.spend_usd,+r.qualified_trials),observed_paid_cac:mature?divide(+r.spend_usd,+r.first_paid_customers):null,trial_to_paid:mature?divide(+r.first_paid_customers,+r.qualified_trials):null,review:+r.spend_usd>=30&&+r.qualified_trials===0?'PAUSE_EXPANSION_DIAGNOSE':mature?'REVIEW_WITH_SAMPLE_SIZE':'PAID_COHORT_NOT_MATURE'};
}
module.exports={metrics};
if(require.main===module){
 const rows=fs.readFileSync(process.argv[2],'utf8').trim().split(/\r?\n/),keys=rows.shift().split(',');
 const output=rows.filter(Boolean).map(line=>{const v=line.split(',');if(v.length!==keys.length)throw Error('Simple CSV expects one value per column; no embedded commas');return metrics(Object.fromEntries(keys.map((k,i)=>[k,v[i]])));});
 console.log(JSON.stringify({status:output.length?'CALCULATED':'NO_ACCOUNT_DATA',rows:output},null,2));
}
