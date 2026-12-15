"""Validate or apply the paused, capped Line + Microsoft Store Search configuration."""
from __future__ import annotations
import argparse, json, sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent))
from google.protobuf import field_mask_pb2
from google_sdk import sdk_client

CID='3166448003'; STORE='24271230870'; LINE='24276706955'; CAP_MICROS=3_330_000; CPC=490_000
EXPECTED={LINE:'JE Horizon | Line US only | through 2026-10-22', STORE:'JE Horizon | Store global | through 2026-10-22'}
EXPECTED_GROUPS={'Line by JE Horizon | US','FilePerch | Store','OmniHorizon | Store','PyRe GPU | Store','Wittlet | Store'}

def mask(*paths): return field_mask_pb2.FieldMask(paths=list(paths))
def main():
 p=argparse.ArgumentParser();p.add_argument('action',choices=['validate','apply','verify']);a=p.parse_args()
 c=sdk_client(); svc=c.get_service('GoogleAdsService')
 camps={str(r.campaign.id):r.campaign for r in svc.search(customer_id=CID,query=f"SELECT campaign.id,campaign.name,campaign.status,campaign_budget.amount_micros FROM campaign WHERE campaign.id IN ({LINE},{STORE})")}
 if set(camps)!=set(EXPECTED) or any(camps[k].name!=v for k,v in EXPECTED.items()): raise SystemExit('campaign identity mismatch')
 total=sum(r.campaign_budget.amount_micros for r in svc.search(customer_id=CID,query=f"SELECT campaign.id,campaign_budget.amount_micros FROM campaign WHERE campaign.id IN ({LINE},{STORE})"))
 if total>CAP_MICROS: raise SystemExit(f'budget cap exceeded: {total}')
 rows=list(svc.search(customer_id=CID,query=f"SELECT ad_group.resource_name,ad_group.name,ad_group.status,ad_group.cpc_bid_micros FROM ad_group WHERE campaign.id IN ({LINE},{STORE})"))
 if {r.ad_group.name for r in rows}!=EXPECTED_GROUPS: raise SystemExit('ad group identity mismatch')
 if a.action=='verify':
  payload={'daily_budget_micros':total,'daily_cap_micros':CAP_MICROS,'campaigns':[{ 'id':k,'status':v.status.name} for k,v in camps.items()],'groups':[{ 'name':r.ad_group.name,'status':r.ad_group.status.name,'cpc_bid_micros':r.ad_group.cpc_bid_micros} for r in rows]}
  print(json.dumps(payload,indent=2));return
 ops=[]
 for cid,camp in camps.items():
  if camp.status.name!='PAUSED':
   op=c.get_type('CampaignOperation');op.update.resource_name=camp.resource_name;op.update.status=c.enums.CampaignStatusEnum.PAUSED;c.copy_from(op.update_mask,mask('status'));ops.append(op)
 group_ops=[]
 for r in rows:
  if r.ad_group.status.name!='PAUSED' or r.ad_group.cpc_bid_micros!=CPC:
   op=c.get_type('AdGroupOperation');op.update.resource_name=r.ad_group.resource_name;op.update.status=c.enums.AdGroupStatusEnum.PAUSED;op.update.cpc_bid_micros=CPC;c.copy_from(op.update_mask,mask('status','cpc_bid_micros'));group_ops.append(op)
 # Wittlet ad only: retain its Store URL and 15/4 RSA layout, replacing stale commercial claims.
 adrows=list(svc.search(customer_id=CID,query=f"SELECT ad_group_ad.ad.resource_name,ad_group_ad.ad.responsive_search_ad.headlines,ad_group_ad.ad.responsive_search_ad.descriptions FROM ad_group_ad WHERE campaign.id={STORE} AND ad_group.name='Wittlet | Store' AND ad_group_ad.status != 'REMOVED'"))
 if len(adrows)!=1: raise SystemExit('expected one Wittlet RSA')
 adrow=adrows[0]; hs=[x.text for x in adrow.ad_group_ad.ad.responsive_search_ad.headlines]; ds=[x.text for x in adrow.ad_group_ad.ad.responsive_search_ad.descriptions]
 changes={'First month is free':'Free base app on Windows','Then $0.99 a month':'Optional Pro $0.99/month','Or $12 for the year':'Optional Pro $9.99/year'}
 hs=[changes.get(x,x) for x in hs]; ds=['Free base app from Microsoft Store. Optional Pro is $9.99/year or $0.99/month.' if x.startswith('The first month is free.') else x for x in ds]
 if len(hs)!=15 or len(ds)!=4 or any(len(x)>30 for x in hs) or any(len(x)>90 for x in ds) or any('$12' in x for x in hs+ds): raise SystemExit('Wittlet RSA contract failed')
 adops=[]
 if hs!=[x.text for x in adrow.ad_group_ad.ad.responsive_search_ad.headlines] or ds!=[x.text for x in adrow.ad_group_ad.ad.responsive_search_ad.descriptions]:
  op=c.get_type('AdOperation');ad=op.update;ad.resource_name=adrow.ad_group_ad.ad.resource_name
  for text in hs:
   asset=c.get_type('AdTextAsset');asset.text=text;ad.responsive_search_ad.headlines.append(asset)
  for text in ds:
   asset=c.get_type('AdTextAsset');asset.text=text;ad.responsive_search_ad.descriptions.append(asset)
  c.copy_from(op.update_mask,mask('responsive_search_ad.headlines','responsive_search_ad.descriptions'));adops.append(op)
 for service,req_type,operations in [(c.get_service('CampaignService'),'MutateCampaignsRequest',ops),(c.get_service('AdGroupService'),'MutateAdGroupsRequest',group_ops),(c.get_service('AdService'),'MutateAdsRequest',adops)]:
  if not operations: continue
  req=c.get_type(req_type);req.customer_id=CID;req.operations.extend(operations);req.validate_only=True;service.__getattribute__({'MutateCampaignsRequest':'mutate_campaigns','MutateAdGroupsRequest':'mutate_ad_groups','MutateAdsRequest':'mutate_ads'}[req_type])(request=req)
 if a.action=='apply':
  if ops: c.get_service('CampaignService').mutate_campaigns(customer_id=CID,operations=ops)
  if group_ops: c.get_service('AdGroupService').mutate_ad_groups(customer_id=CID,operations=group_ops)
  if adops: c.get_service('AdService').mutate_ads(customer_id=CID,operations=adops)
 print(json.dumps({'validate_only_passed':True,'campaign_pauses':len(ops),'adgroup_pause_and_bid_updates':len(group_ops),'wittlet_creative_updates':len(adops),'total_daily_budget_micros':total,'daily_cap_micros':CAP_MICROS,'max_cpc_micros':CPC},indent=2))
if __name__=='__main__': main()
