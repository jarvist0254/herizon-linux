"""Idempotent product-image upload and scoped attachment. No delivery changes."""
import sys,json,hashlib
from pathlib import Path
from google.protobuf.json_format import MessageToDict
from google.ads.googleads.errors import GoogleAdsException
from google_sdk import sdk_client,query,HERE
from refresh_20260914 import CID,CAM
OUT=HERE/'field-completion-20260914'
def main():
    c=sdk_client();q=lambda s:query(c,CID,s)
    state=q(f'SELECT campaign.status,campaign_budget.amount_micros FROM campaign WHERE campaign.id = {CAM}')[0]
    assert state.campaign.status.name=='PAUSED' and state.campaign_budget.amount_micros==10000000
    groups=q(f'SELECT ad_group.name,ad_group.resource_name,ad_group.status FROM ad_group WHERE campaign.id = {CAM} AND ad_group.status != REMOVED')
    assert len(groups)==4 and all(r.ad_group.status.name=='PAUSED' for r in groups)
    byname={r.ad_group.name.split(' | ')[0]:r.ad_group.resource_name for r in groups}
    rows=q(f'SELECT campaign.id,ad_group.name,ad_group_asset.resource_name,ad_group_asset.status,ad_group_asset.primary_status,ad_group_asset.primary_status_reasons,asset.resource_name,asset.name,asset.image_asset.full_size.width_pixels,asset.image_asset.full_size.height_pixels,asset.image_asset.full_size.url FROM ad_group_asset WHERE campaign.id = {CAM} AND ad_group_asset.field_type = AD_IMAGE AND ad_group_asset.status != REMOVED')
    if sys.argv[1]=='verify':
        assert len(rows)==20,len(rows)
        assert all(r.ad_group_asset.status.name=='ENABLED' for r in rows)
        records=[MessageToDict(type(r).pb(r)) for r in rows]
        (OUT/'images-readback.json').write_text(json.dumps(records,indent=2))
        print(json.dumps({'attached':len(rows),'groups':{key:sum(r.ad_group.name.startswith(key+' | ') for r in rows) for key in byname},'statuses':{s:sum(r.ad_group_asset.primary_status.name==s for r in rows) for s in set(r.ad_group_asset.primary_status.name for r in rows)},'campaign':'PAUSED','daily_budget_usd':10}));return
    assert len(rows)==0,'Images already present; use verify instead of duplicating'
    records=json.loads((OUT/'images'/'manifest.json').read_text());assert len(records)==20
    ops=[]
    for i,r in enumerate(records):
        payload=Path(r['path']).read_bytes();assert hashlib.sha256(payload).hexdigest()==r['sha256']
        assert hashlib.sha256(Path(r['source']).read_bytes()).hexdigest()==r['source_sha256']
        op=c.get_type('MutateOperation');a=op.asset_operation.create;a.resource_name=f'customers/{CID}/assets/{-3000-i}';a.name='JEH-IMG-20260914 '+Path(r['path']).stem;a.image_asset.data=payload;ops.append(op)
        op=c.get_type('MutateOperation');link=op.ad_group_asset_operation.create;link.ad_group=byname[r['group']];link.asset=a.resource_name;link.field_type=c.enums.AssetFieldTypeEnum.AD_IMAGE;link.status=c.enums.AssetLinkStatusEnum.ENABLED;ops.append(op)
    req=c.get_type('MutateGoogleAdsRequest');req.customer_id=CID;req.mutate_operations.extend(ops);req.partial_failure=False;req.validate_only=True
    svc=c.get_service('GoogleAdsService');svc.mutate(request=req);print('IMAGE_VALIDATION_PASSED')
    if sys.argv[1]=='apply':
        req.validate_only=False;res=svc.mutate(request=req);(OUT/'image-mutation.json').write_text(json.dumps(MessageToDict(type(res).pb(res)),indent=2));print('20_IMAGES_UPLOADED_AND_ATTACHED')
if __name__=='__main__':
    try:main()
    except GoogleAdsException as e:
        result={'request_id':e.request_id,'errors':[{'code':str(x.error_code),'message':x.message,'location':str(x.location)} for x in e.failure.errors]}
        (OUT/'image-api-error.json').write_text(json.dumps(result,indent=2));print(json.dumps(result));sys.exit(2)
