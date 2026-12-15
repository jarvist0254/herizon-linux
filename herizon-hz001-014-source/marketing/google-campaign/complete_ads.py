"""Complete only the named paused software campaign; preserve zero enabled campaigns."""
import argparse
import json
from datetime import datetime, timezone
from pathlib import Path
from google_sdk import sdk_client, plan, query, HERE
from google.ads.googleads.errors import GoogleAdsException

CID = '3166448003'
CAMPAIGN = '24227564609'


def require(condition, message):
    if not condition:
        raise ValueError(message)


def validate_assets(data):
    for group in data['ad_groups']:
        require(len(group['headlines']) == 15 and len(set(group['headlines'])) == 15, 'Campaign completion guard failed')
        require(len(group['descriptions']) == 4 and len(set(group['descriptions'])) == 4, 'Campaign completion guard failed')
        require(len(group['sitelinks']) == 6 and len(group['callouts']) == 4, 'Campaign completion guard failed')
        for text, url, line1, line2 in group['sitelinks']:
            require(text and len(text) <= 25 and line1 and (len(line1) <= 35) and line2 and (len(line2) <= 35), 'Campaign completion guard failed')
            require(url.startswith(('https://jehorizon.com/', 'https://leadrescue.jehorizon.com/')), 'Campaign completion guard failed')
        require(len({s[0] for s in group['sitelinks']}) == 6, 'Campaign completion guard failed')
        require(all((x and len(x) <= 25 for x in group['callouts'])), 'Campaign completion guard failed')


def prepare(client, data, live_ads, old_assets):
    operations = []
    index = -100
    groups = {g['name']: g for g in data['ad_groups']}
    for row in live_ads:
        group = groups[row.ad_group.name]
        op = client.get_type('MutateOperation')
        change = op.ad_operation
        ad = change.update
        ad.resource_name = row.ad_group_ad.ad.resource_name
        ad.final_urls.append(group['url'])
        ad.final_mobile_urls.append(group['url'])
        ad.responsive_search_ad.path1 = group['path1']
        ad.responsive_search_ad.path2 = group['path2']
        for attribute in ('headlines', 'descriptions'):
            for number, text in enumerate(group[attribute]):
                a = client.get_type('AdTextAsset')
                a.text = text
                if attribute == 'headlines' and number == 0:
                    a.pinned_field = client.enums.ServedAssetFieldTypeEnum.HEADLINE_1
                getattr(ad.responsive_search_ad, attribute).append(a)
        change.update_mask.paths.extend(['final_urls', 'final_mobile_urls', 'responsive_search_ad.headlines', 'responsive_search_ad.descriptions', 'responsive_search_ad.path1', 'responsive_search_ad.path2'])
        operations.append(op)
        for kind, definitions in [('SITELINK', group['sitelinks']), ('CALLOUT', group['callouts'])]:
            for number, definition in enumerate(definitions):
                asset_op = client.get_type('MutateOperation')
                asset = asset_op.asset_operation.create
                asset.resource_name = f'customers/{CID}/assets/{index}'
                index -= 1
                asset.name = f'JEH20260908 | {group["name"]} | {kind} {number+1}'
                if kind == 'SITELINK':
                    text, url, line1, line2 = definition
                    asset.final_urls.append(url)
                    asset.final_mobile_urls.append(url)
                    asset.sitelink_asset.link_text = text
                    asset.sitelink_asset.description1 = line1
                    asset.sitelink_asset.description2 = line2
                else:
                    asset.callout_asset.callout_text = definition
                operations.append(asset_op)
                link_op = client.get_type('MutateOperation')
                link = link_op.ad_group_asset_operation.create
                link.asset = asset.resource_name
                link.ad_group = row.ad_group.resource_name
                link.field_type = getattr(client.enums.AssetFieldTypeEnum, kind)
                link.status = client.enums.AssetLinkStatusEnum.PAUSED
                operations.append(link_op)
    business = client.get_type('MutateOperation')
    business.asset_operation.create.resource_name = f'customers/{CID}/assets/{index}'
    business.asset_operation.create.name = 'JEH20260908 | Business name'
    business.asset_operation.create.text_asset.text = 'JE Horizon'
    operations.append(business)
    association = client.get_type('MutateOperation')
    association.campaign_asset_operation.create.campaign = f'customers/{CID}/campaigns/{CAMPAIGN}'
    association.campaign_asset_operation.create.asset = business.asset_operation.create.resource_name
    association.campaign_asset_operation.create.field_type = client.enums.AssetFieldTypeEnum.BUSINESS_NAME
    association.campaign_asset_operation.create.status = client.enums.AssetLinkStatusEnum.PAUSED
    operations.append(association)
    # Only the observed legacy retail associations; assets themselves are preserved.
    for row in old_assets:
        op = client.get_type('MutateOperation')
        op.customer_asset_operation.update.resource_name = row.customer_asset.resource_name
        op.customer_asset_operation.update.status = client.enums.AssetLinkStatusEnum.PAUSED
        op.customer_asset_operation.update_mask.paths.append('status')
        operations.append(op)
    return operations


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('action', choices=['validate', 'apply', 'verify'])
    args = parser.parse_args()
    data = plan()
    validate_assets(data)
    client = sdk_client()
    current = query(client, CID, f'SELECT campaign.name, campaign.status, campaign_budget.amount_micros FROM campaign WHERE campaign.id = {CAMPAIGN}')[0]
    require(current.campaign.name == data['name'] and current.campaign.status.name == 'PAUSED', 'Campaign completion guard failed')
    require(current.campaign_budget.amount_micros == 10000000, 'Campaign completion guard failed')
    require(not query(client, CID, "SELECT campaign.id FROM campaign WHERE campaign.status = 'ENABLED'"), 'Campaign completion guard failed')
    live_ads = query(client, CID, f'SELECT ad_group.name, ad_group.resource_name, ad_group.status, ad_group_ad.ad.resource_name, ad_group_ad.status, ad_group_ad.ad_strength, ad_group_ad.action_items, ad_group_ad.ad.responsive_search_ad.headlines, ad_group_ad.ad.responsive_search_ad.descriptions, ad_group_ad.ad.final_urls, ad_group_ad.ad.final_mobile_urls FROM ad_group_ad WHERE campaign.id = {CAMPAIGN}')
    require(len(live_ads) == 3, 'Campaign completion guard failed')
    require(all((x.ad_group_ad.status.name == 'PAUSED' and x.ad_group.status.name == 'PAUSED' for x in live_ads)), 'Campaign completion guard failed')
    if args.action == 'verify':
        report = []
        assets = query(client, CID, f'SELECT campaign.id, ad_group.name, ad_group_asset.field_type, ad_group_asset.status, asset.sitelink_asset.link_text, asset.sitelink_asset.description1, asset.sitelink_asset.description2, asset.final_urls, asset.callout_asset.callout_text FROM ad_group_asset WHERE campaign.id = {CAMPAIGN}')
        for row in live_ads:
            planned = next(g for g in data['ad_groups'] if g['name'] == row.ad_group.name)
            rsa = row.ad_group_ad.ad.responsive_search_ad
            require([x.text for x in rsa.headlines] == planned['headlines'], 'Campaign completion guard failed')
            require([x.text for x in rsa.descriptions] == planned['descriptions'], 'Campaign completion guard failed')
            require(list(row.ad_group_ad.ad.final_urls) == [planned['url']], 'Campaign completion guard failed')
            require(list(row.ad_group_ad.ad.final_mobile_urls) == [planned['url']], 'Campaign completion guard failed')
            associated = [x for x in assets if x.ad_group.name == row.ad_group.name]
            require(len(associated) == 10, 'Campaign completion guard failed')
            require(all((x.ad_group_asset.status.name == 'PAUSED' for x in associated)), 'Campaign completion guard failed')
            sitelinks = [x for x in associated if x.ad_group_asset.field_type.name == 'SITELINK']
            require(len(sitelinks) == 6, 'Campaign completion guard failed')
            require(all((x.asset.sitelink_asset.description1 and x.asset.sitelink_asset.description2 and x.asset.final_urls for x in sitelinks)), 'Campaign completion guard failed')
            report.append({'group': row.ad_group.name, 'headlines': len(rsa.headlines), 'descriptions': len(rsa.descriptions), 'sitelinks': 6, 'callouts': 4, 'status': row.ad_group_ad.status.name, 'google_ad_strength': row.ad_group_ad.ad_strength.name, 'google_action_items': [str(x) for x in row.ad_group_ad.action_items]})
        remaining = query(client, CID, "SELECT customer_asset.resource_name FROM customer_asset WHERE customer_asset.status = 'ENABLED' AND customer_asset.field_type IN ('SITELINK','CALLOUT')")
        require(not remaining, 'Unexpected inherited account assets remain enabled')
        result = {'verified_at': datetime.now(timezone.utc).isoformat(), 'campaign_id': CAMPAIGN, 'result': 'FULL_COPY_AND_ASSETS_VERIFIED_PAUSED', 'ads': report}
        (HERE/'asset-readback.json').write_text(json.dumps(result, indent=2), encoding='utf-8')
        print(json.dumps(result))
        return
    require(not query(client, CID, f'SELECT campaign.id, ad_group_asset.resource_name FROM ad_group_asset WHERE campaign.id = {CAMPAIGN}'), 'Asset associations already exist; refusing duplicate creation')
    old_assets = query(client, CID, "SELECT customer_asset.resource_name, customer_asset.field_type, asset.sitelink_asset.link_text, asset.callout_asset.callout_text FROM customer_asset WHERE customer_asset.status = 'ENABLED' AND customer_asset.field_type IN ('SITELINK','CALLOUT')")
    allowed_legacy = {'Shop All Under $25','Under $10 Deals','Best Sellers','Gifts Under $25','Small Space Solutions','Shop All Products','Under $25','Under $15','Under $10','Gift Ideas','Trending Smart Finds','Secure Checkout','Limited Time Deals'}
    require(all(((x.asset.sitelink_asset.link_text or x.asset.callout_asset.callout_text) in allowed_legacy for x in old_assets)), 'Unexpected shared asset: review before changes')
    backup = [{'resource_name': x.customer_asset.resource_name, 'previous_status': 'ENABLED', 'text': x.asset.sitelink_asset.link_text or x.asset.callout_asset.callout_text} for x in old_assets]
    (HERE/'legacy-account-asset-associations.json').write_text(json.dumps(backup,indent=2),encoding='utf-8')
    operations = prepare(client, data, live_ads, old_assets)
    request = client.get_type('MutateGoogleAdsRequest')
    request.customer_id = CID
    request.mutate_operations.extend(operations)
    request.partial_failure = False
    request.validate_only = True
    service = client.get_service('GoogleAdsService')
    service.mutate(request=request)
    print(json.dumps({'validation':'PASSED','operations':len(operations),'legacy_associations_to_pause':len(old_assets)}))
    if args.action == 'apply':
        request.validate_only = False
        service.mutate(request=request)
        print('APPLIED_WITHOUT_ENABLING_CAMPAIGN_OR_ADS')


if __name__ == '__main__':
    try:
        main()
    except GoogleAdsException as exc:
        print(json.dumps({'result': 'GOOGLE_API_REJECTED', 'errors': [{'code': str(e.error_code).strip(), 'message': e.message} for e in exc.failure.errors]}))
        raise SystemExit(2)
