"""Replace two redundant image links with disclosed synthetic Lead Rescue images."""
import json,sys,struct,hashlib
from google.protobuf.json_format import MessageToDict
from google.ads.googleads.errors import GoogleAdsException
from google_sdk import sdk_client,query,HERE
from refresh_20260914 import CID,CAM
OUT=HERE/'field-completion-20260914'
def main():
    c=sdk_client();q=lambda s:query(c,CID,s)
    row=q(f'SELECT campaign.status,campaign_budget.amount_micros FROM campaign WHERE campaign.id = {CAM}')[0]
    assert row.campaign.status.name=='PAUSED' and row.campaign_budget.amount_micros==10000000
    sql=f'SELECT campaign.id,ad_group.name,ad_group_asset.resource_name,ad_group_asset.status,ad_group_asset.primary_status,ad_group_asset.primary_status_reasons,asset.resource_name,asset.name,asset.image_asset.full_size.width_pixels,asset.image_asset.full_size.height_pixels,asset.synthetic_content_info.advertiser_attestation.status FROM ad_group_asset WHERE campaign.id = {CAM} AND ad_group_asset.field_type = AD_IMAGE AND ad_group_asset.status != REMOVED'
    rows=q(sql);assert len(rows)==20
    if sys.argv[1]=='verify':
        lead=[r for r in rows if r.ad_group.name.startswith('Lead Rescue |')]
        assert len(lead)==2 and all(r.ad_group_asset.status.name=='ENABLED' for r in lead)
        assert all(r.asset.synthetic_content_info.advertiser_attestation.status.name=='IS_SYNTHETIC' for r in lead)
        ads=q(f'SELECT ad_group.status,ad_group_ad.status FROM ad_group_ad WHERE campaign.id = {CAM}')
        assert len(ads)==4 and all(r.ad_group.status.name==r.ad_group_ad.status.name=='PAUSED' for r in ads)
        (OUT/'final-images-readback.json').write_text(json.dumps([MessageToDict(type(r).pb(r)) for r in rows],indent=2))
        print(json.dumps({'images':20,'groups':{k:sum(r.ad_group.name.startswith(k+' |') for r in rows) for k in ['Wittlet','FilePerch','PyRe','Lead Rescue']},'lead_status':[r.ad_group_asset.primary_status.name for r in lead],'synthetic_disclosure':'VERIFIED','delivery':'PAUSED','budget_usd':10}));return
    old=[r for r in rows if r.asset.name in ['JEH-IMG-20260914 wittlet-orbit-glacier-landscape','JEH-IMG-20260914 wittlet-muse-glacier-landscape']]
    assert len(old)==2 and not any(r.ad_group.name.startswith('Lead Rescue |') for r in rows)
    lead=q(f"SELECT ad_group.resource_name,ad_group.status FROM ad_group WHERE campaign.id = {CAM} AND ad_group.name = 'Lead Rescue | Contractor Follow-up'")
    assert len(lead)==1 and lead[0].ad_group.status.name=='PAUSED'
    (OUT/'replaced-image-links.json').write_text(json.dumps([MessageToDict(type(r).pb(r)) for r in old],indent=2))
    ops=[];manifest=[]
    for r in old:
        op=c.get_type('MutateOperation');op.ad_group_asset_operation.remove=r.ad_group_asset.resource_name;ops.append(op)
    for i,name in enumerate(['lead-rescue-owner-square.png','lead-rescue-office-landscape.png']):
        path=OUT/'images'/name;data=path.read_bytes();w,h=struct.unpack('>II',data[16:24]);assert len(data)<5120000 and ((i==0 and w==h) or (i==1 and abs(w/h-1.91)<.02))
        op=c.get_type('MutateOperation');a=op.asset_operation.create;a.resource_name=f'customers/{CID}/assets/{-4000-i}';a.name='JEH-IMG-20260914 '+name[:-4];a.image_asset.data=data
        a.synthetic_content_info.advertiser_attestation.status=c.enums.SyntheticContentAttestationStatusEnum.IS_SYNTHETIC
        a.synthetic_content_info.advertiser_attestation.source=c.enums.SyntheticContentSourceEnum.ADVERTISER_ATTESTED
        ops.append(op)
        op=c.get_type('MutateOperation');link=op.ad_group_asset_operation.create;link.ad_group=lead[0].ad_group.resource_name;link.asset=a.resource_name;link.field_type=c.enums.AssetFieldTypeEnum.AD_IMAGE;link.status=c.enums.AssetLinkStatusEnum.ENABLED;ops.append(op)
        manifest.append({'path':str(path),'size':[w,h],'sha256':hashlib.sha256(data).hexdigest(),'synthetic':True})
    req=c.get_type('MutateGoogleAdsRequest');req.customer_id=CID;req.mutate_operations.extend(ops);req.partial_failure=False;req.validate_only=True
    svc=c.get_service('GoogleAdsService');svc.mutate(request=req);print('LEAD_IMAGES_VALIDATED')
    if sys.argv[1]=='apply':
        req.validate_only=False;res=svc.mutate(request=req);(OUT/'lead-image-mutation.json').write_text(json.dumps(MessageToDict(type(res).pb(res)),indent=2));(OUT/'lead-image-manifest.json').write_text(json.dumps(manifest,indent=2));print('LEAD_IMAGES_ATTACHED')
if __name__=='__main__':
    try:main()
    except GoogleAdsException as e:
        print(json.dumps({'errors':[{'code':str(x.error_code),'message':x.message} for x in e.failure.errors]}));sys.exit(2)
