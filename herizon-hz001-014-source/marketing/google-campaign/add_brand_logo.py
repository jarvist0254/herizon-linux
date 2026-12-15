"""Attach the user's exact Desktop JE logo to the paused campaign."""
import hashlib
import json
import struct
from google_sdk import sdk_client, query, HERE

CID = '3166448003'
CAMPAIGN = '24227564609'


def main():
    client = sdk_client()
    row = query(client, CID, f'SELECT campaign.status, campaign_budget.amount_micros FROM campaign WHERE campaign.id = {CAMPAIGN}')[0]
    if row.campaign.status.name != 'PAUSED' or row.campaign_budget.amount_micros != 10_000_000:
        raise ValueError('Campaign must stay paused at USD10 average daily budget')
    existing = query(client, CID, f"SELECT campaign.id, campaign_asset.asset FROM campaign_asset WHERE campaign.id = {CAMPAIGN} AND campaign_asset.field_type = 'BUSINESS_LOGO'")
    if existing:
        raise ValueError('Business logo already attached; refusing duplicate creation')
    payload = (HERE/'assets/je-logo.png').read_bytes()
    if payload[:8] != b'\x89PNG\r\n\x1a\n':
        raise ValueError('Expected the approved PNG logo')
    width, height = struct.unpack('>II', payload[16:24])
    if width != height or width < 128 or len(payload) > 5_120_000:
        raise ValueError('Business logo dimensions or file size do not qualify')
    asset_op = client.get_type('MutateOperation')
    asset = asset_op.asset_operation.create
    asset.resource_name = f'customers/{CID}/assets/-1'
    asset.name = 'JEH20260908 | Desktop JE logo'
    asset.image_asset.data = payload
    link_op = client.get_type('MutateOperation')
    link = link_op.campaign_asset_operation.create
    link.campaign = f'customers/{CID}/campaigns/{CAMPAIGN}'
    link.asset = asset.resource_name
    link.field_type = client.enums.AssetFieldTypeEnum.BUSINESS_LOGO
    link.status = client.enums.AssetLinkStatusEnum.PAUSED
    tracking = client.get_type('MutateOperation')
    tracking.campaign_operation.update.resource_name = link.campaign
    tracking.campaign_operation.update.tracking_url_template = '{lpurl}'
    tracking.campaign_operation.update_mask.paths.append('tracking_url_template')
    request = client.get_type('MutateGoogleAdsRequest')
    request.customer_id = CID
    request.mutate_operations.extend([asset_op, link_op, tracking])
    request.partial_failure = False
    request.validate_only = True
    service = client.get_service('GoogleAdsService')
    service.mutate(request=request)
    request.validate_only = False
    service.mutate(request=request)
    rows = query(client, CID, f"SELECT campaign.id, campaign_asset.asset, campaign_asset.field_type, campaign_asset.status, asset.name, asset.text_asset.text, asset.image_asset.full_size.width_pixels, asset.image_asset.full_size.height_pixels FROM campaign_asset WHERE campaign.id = {CAMPAIGN} AND campaign_asset.field_type IN ('BUSINESS_LOGO','BUSINESS_NAME')")
    if len(rows) != 2 or any(x.campaign_asset.status.name != 'PAUSED' for x in rows):
        raise ValueError('Brand asset readback failed')
    result = {'source': 'C:/Users/user/Desktop/fb profile.png', 'sha256': hashlib.sha256(payload).hexdigest(), 'dimensions': [width,height], 'campaign_id': CAMPAIGN, 'brand_assets': [{'asset':x.campaign_asset.asset,'field_type':x.campaign_asset.field_type.name,'status':x.campaign_asset.status.name,'text':x.asset.text_asset.text} for x in rows]}
    (HERE/'brand-readback.json').write_text(json.dumps(result,indent=2),encoding='utf-8')
    print(json.dumps(result))


if __name__ == '__main__':
    main()
