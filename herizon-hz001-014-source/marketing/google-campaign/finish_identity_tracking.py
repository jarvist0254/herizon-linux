"""Enable scoped asset links, not delivery; fill explicit ad tracking and public contact/price assets."""
import json,sys
from google.protobuf.json_format import MessageToDict
from google.ads.googleads.errors import GoogleAdsException
from google_sdk import sdk_client,query,HERE
from refresh_20260914 import CID,CAM,RESOURCE
OUT=HERE/'field-completion-20260914'
def main():
    c=sdk_client();q=lambda sql:query(c,CID,sql)
    state=q(f'SELECT campaign.status,campaign_budget.amount_micros FROM campaign WHERE campaign.id = {CAM}')[0]
    assert state.campaign.status.name=='PAUSED' and state.campaign_budget.amount_micros==10000000
    ca=q(f'SELECT campaign.id,campaign_asset.resource_name,campaign_asset.status,campaign_asset.field_type,asset.resource_name,asset.text_asset.text,asset.image_asset.full_size.url FROM campaign_asset WHERE campaign.id = {CAM} AND campaign_asset.status != REMOVED')
    ga=q(f'SELECT campaign.id,ad_group_asset.resource_name,ad_group_asset.status FROM ad_group_asset WHERE campaign.id = {CAM} AND ad_group_asset.status != REMOVED')
    ads=q(f'SELECT ad_group.name,ad_group.status,ad_group_ad.status,ad_group_ad.ad.resource_name,ad_group_ad.ad.url_custom_parameters FROM ad_group_ad WHERE campaign.id = {CAM}')
    assert len(ads)==4 and all(r.ad_group.status.name==r.ad_group_ad.status.name=='PAUSED' for r in ads)
    for name,rows in [('identity-before.json',ca),('link-status-before.json',ga),('tracking-before.json',ads)]:
        if not (OUT/name).exists():(OUT/name).write_text(json.dumps([MessageToDict(type(r).pb(r)) for r in rows],indent=2))
    ops=[]
    def op(kind):
        x=c.get_type('MutateOperation');ops.append(x);return getattr(x,kind+'_operation')
    for kind,rows in [('campaign_asset',ca),('ad_group_asset',ga)]:
        for row in rows:
            v=getattr(row,kind)
            if v.status.name=='PAUSED':
                x=op(kind);x.update.resource_name=v.resource_name;x.update.status=c.enums.AssetLinkStatusEnum.ENABLED;x.update_mask.paths.append('status')
    assert any(r.campaign_asset.field_type.name=='BUSINESS_NAME' and r.asset.text_asset.text=='JE Horizon' for r in ca)
    assert any(r.campaign_asset.field_type.name=='BUSINESS_LOGO' for r in ca)
    for row in ads:
        x=op('ad');a=x.update;a.resource_name=row.ad_group_ad.ad.resource_name
        a.tracking_url_template='{lpurl}'
        a.final_url_suffix='utm_source=google&utm_medium=cpc&utm_campaign=jehorizon_launch&utm_id={campaignid}&utm_content={adgroupid}-{creative}&utm_term={keyword}&product={_product}&audience={_audience}&stage={_stage}'
        product=row.ad_group.name.split(' | ')[0].lower().replace(' ','-')
        a.url_custom_parameters.extend([p for p in row.ad_group_ad.ad.url_custom_parameters if p.key not in ['product','audience','stage']])
        for key,value in [('product',product),('audience','trade-owners' if product=='lead-rescue' else 'windows-tech'),('stage','waitlist' if product=='lead-rescue' else 'subscription')]:a.url_custom_parameters.append({'key':key,'value':value})
        x.update_mask.paths.extend(['tracking_url_template','final_url_suffix','url_custom_parameters'])
    existing={r.campaign_asset.field_type.name for r in ca}
    if 'CALL' not in existing:
        a=op('asset').create;a.resource_name=f'customers/{CID}/assets/-2000';a.name='JEH-FULL Public support number';a.call_asset.country_code='US';a.call_asset.phone_number='+19104799321';a.call_asset.call_conversion_reporting_state=c.enums.CallConversionReportingStateEnum.DISABLED
        x=op('campaign_asset').create;x.campaign=RESOURCE;x.asset=a.resource_name;x.field_type=c.enums.AssetFieldTypeEnum.CALL;x.status=c.enums.AssetLinkStatusEnum.ENABLED
    if 'PRICE' not in existing:
        a=op('asset').create;a.resource_name=f'customers/{CID}/assets/-2001';a.name='JEH-FULL Annual software subscriptions';a.price_asset.type_=c.enums.PriceExtensionTypeEnum.BRANDS;a.price_asset.language_code='en'
        for brand,desc,price,url in [('Wittlet','Desktop AI subscription',12000000,'https://jehorizon.com/wittlet/#pricing'),('PyRe','Python run subscription',29990000,'https://jehorizon.com/pyre/#pricing'),('FilePerch','File search subscription',29990000,'https://jehorizon.com/files/#pricing')]:
            a.price_asset.price_offerings.append({'header':brand,'description':desc,'price':{'amount_micros':price,'currency_code':'USD'},'unit':c.enums.PriceExtensionPriceUnitEnum.PER_YEAR,'final_url':url,'final_mobile_url':url})
        x=op('campaign_asset').create;x.campaign=RESOURCE;x.asset=a.resource_name;x.field_type=c.enums.AssetFieldTypeEnum.PRICE;x.status=c.enums.AssetLinkStatusEnum.ENABLED
    request=c.get_type('MutateGoogleAdsRequest');request.customer_id=CID;request.mutate_operations.extend(ops);request.partial_failure=False;request.validate_only=True
    svc=c.get_service('GoogleAdsService');svc.mutate(request=request);print('IDENTITY_TRACKING_VALIDATED',len(ops))
    if sys.argv[1]=='apply':
        request.validate_only=False;r=svc.mutate(request=request);(OUT/'identity-tracking-mutation.json').write_text(json.dumps(MessageToDict(type(r).pb(r)),indent=2));print('ASSETS_USABLE_DELIVERY_STILL_PAUSED')
if __name__=='__main__':
    try:main()
    except GoogleAdsException as e:
        print(json.dumps({'request_id':e.request_id,'errors':[{'code':str(x.error_code),'message':x.message,'location':str(x.location)} for x in e.failure.errors]}));sys.exit(2)
