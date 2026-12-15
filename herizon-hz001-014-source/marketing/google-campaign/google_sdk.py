"""Single paused campaign only. No enable, scheduling, or account-setting commands."""
import argparse
import json
import os
from pathlib import Path

from dotenv import dotenv_values
from google.ads.googleads.client import GoogleAdsClient
from google.ads.googleads.errors import GoogleAdsException
from google.auth.credentials import AnonymousCredentials
from google.auth.exceptions import RefreshError
from google.api_core.exceptions import GoogleAPICallError
from inspect_analytics import existing_service_credentials

HERE = Path(__file__).resolve().parent
ARCHIVE = Path('D:/project_cold/auton dropshipper')


def sdk_client():
    # The archived user OAuth client is deleted. Use the existing service identity.
    saved = dotenv_values(ARCHIVE / 'fly_secrets.env')
    token = os.environ.get('GOOGLE_ADS_DEVELOPER_TOKEN') or saved.get('GOOGLE_ADS_DEVELOPER_TOKEN')
    if not token:
        raise ValueError('Missing GOOGLE_ADS_DEVELOPER_TOKEN')
    return GoogleAdsClient(credentials=existing_service_credentials(['https://www.googleapis.com/auth/adwords']),
                           developer_token=token, use_proto_plus=True)


def plan():
    data = json.loads((HERE / 'campaign.json').read_text(encoding='utf-8'))
    supplement = json.loads((HERE / 'complete_assets.json').read_text(encoding='utf-8'))
    for group in data['ad_groups']:
        group.update(supplement['groups'][group['name']])
    if data['status'] != 'PAUSED' or any(g['status'] != 'PAUSED' for g in data['ad_groups']):
        raise ValueError('Campaign and every ad group must remain PAUSED')
    if data['customer_id'] != '3166448003' or data['manager_id'] != '6411170003':
        raise ValueError('Unexpected Ads account')
    # $3.28/day * 30.4 days = $99.71. Google will not bill more than daily times 30.4.
    if data['currency'] != 'USD' or data['daily_budget_micros'] != 3_280_000:
        raise ValueError('Only a USD 3.28 average daily budget is authorized ($100 over 30 days)')
    if len(data['ad_groups']) != 3 or not 0 < data['cpc_bid_micros'] <= 750_000:
        raise ValueError('Unexpected group count or CPC bid')
    allowed = {'https://leadrescue.jehorizon.com/', 'https://jehorizon.com/pyre/', 'https://jehorizon.com/files/'}
    if {g['url'] for g in data['ad_groups']} != allowed:
        raise ValueError('Unexpected landing pages')
    for group in data['ad_groups']:
        if not 3 <= len(group['headlines']) <= 15 or not 2 <= len(group['descriptions']) <= 4:
            raise ValueError('Invalid responsive ad asset count')
        if any(not t or len(t) > 30 for t in group['headlines']):
            raise ValueError('Headline exceeds 30 characters')
        if any(not t or len(t) > 90 for t in group['descriptions']):
            raise ValueError('Description exceeds 90 characters')
        if any(len(group[k]) > 15 for k in ('path1', 'path2')):
            raise ValueError('Display path exceeds 15 characters')
    return data


def build(client, data):
    cid = data['customer_id']
    budget = f'customers/{cid}/campaignBudgets/-1'
    campaign = f'customers/{cid}/campaigns/-2'
    ops = []

    def create(kind):
        op = client.get_type('MutateOperation')
        ops.append(op)
        return getattr(op, kind + '_operation').create

    b = create('campaign_budget')
    b.resource_name = budget
    b.name = data['name'] + ' | USD3.28 daily ($100 / 30 days)'
    b.amount_micros = 3_280_000
    b.explicitly_shared = False  # One campaign; its three groups draw from this budget.
    b.delivery_method = client.enums.BudgetDeliveryMethodEnum.STANDARD
    c = create('campaign')
    c.resource_name = campaign
    c.name = data['name']
    c.status = client.enums.CampaignStatusEnum.PAUSED
    c.advertising_channel_type = client.enums.AdvertisingChannelTypeEnum.SEARCH
    c.campaign_budget = budget
    c.manual_cpc = client.get_type('ManualCpc')
    c.contains_eu_political_advertising = client.enums.EuPoliticalAdvertisingStatusEnum.DOES_NOT_CONTAIN_EU_POLITICAL_ADVERTISING
    c.network_settings.target_google_search = True
    c.network_settings.target_search_network = False
    c.network_settings.target_content_network = False
    c.network_settings.target_partner_search_network = False
    c.geo_target_type_setting.positive_geo_target_type = client.enums.PositiveGeoTargetTypeEnum.PRESENCE
    c.geo_target_type_setting.negative_geo_target_type = client.enums.NegativeGeoTargetTypeEnum.PRESENCE
    c.final_url_suffix = 'utm_source=google&utm_medium=cpc&utm_campaign=jehorizon_launch&utm_id={campaignid}&utm_content={adgroupid}-{creative}&utm_term={keyword}'
    for field, value in [('location', data['location']), ('language', data['language'])]:
        criterion = create('campaign_criterion')
        criterion.campaign = campaign
        setattr(getattr(criterion, field), 'geo_target_constant' if field == 'location' else 'language_constant', value)
    for term in data['negative_keywords']:
        criterion = create('campaign_criterion')
        criterion.campaign = campaign
        criterion.negative = True
        criterion.keyword.text = term
        criterion.keyword.match_type = client.enums.KeywordMatchTypeEnum.PHRASE
    for index, group in enumerate(data['ad_groups']):
        group_resource = f'customers/{cid}/adGroups/{-3-index}'
        g = create('ad_group')
        g.resource_name = group_resource
        g.name = group['name']
        g.campaign = campaign
        g.status = client.enums.AdGroupStatusEnum.PAUSED
        g.type_ = client.enums.AdGroupTypeEnum.SEARCH_STANDARD
        g.cpc_bid_micros = data['cpc_bid_micros']
        ad = create('ad_group_ad')
        ad.ad_group = group_resource
        ad.status = client.enums.AdGroupAdStatusEnum.PAUSED
        ad.ad.final_urls.append(group['url'])
        rsa = ad.ad.responsive_search_ad
        rsa.path1, rsa.path2 = group['path1'], group['path2']
        for attr in ('headlines', 'descriptions'):
            for value in group[attr]:
                asset = client.get_type('AdTextAsset')
                asset.text = value
                getattr(rsa, attr).append(asset)
        for negative, terms in [(False, group['keywords']), (True, group['negative_keywords'])]:
            for term in terms:
                matches = ['PHRASE'] if negative else ['EXACT', 'PHRASE']
                for match in matches:
                    k = create('ad_group_criterion')
                    k.ad_group = group_resource
                    k.negative = negative
                    if not negative:
                        k.status = client.enums.AdGroupCriterionStatusEnum.PAUSED
                    k.keyword.text = term
                    k.keyword.match_type = getattr(client.enums.KeywordMatchTypeEnum, match)
    return ops


def query(client, cid, sql):
    return list(client.get_service('GoogleAdsService').search(customer_id=cid, query=sql))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('action', choices=['offline', 'inspect', 'validate', 'create-paused', 'verify'])
    args = parser.parse_args()
    data = plan()
    if args.action == 'offline':
        client = GoogleAdsClient(credentials=AnonymousCredentials(), developer_token='offline', use_proto_plus=True)
        ops = build(client, data)
        print(json.dumps({'status': 'OFFLINE_VALIDATED', 'operations': len(ops), 'campaigns': 1, 'budget_micros': 3_280_000, 'budget_cap_usd': 100, 'window_days': 30, 'all_delivery_entities': 'PAUSED'}))
        return
    client = sdk_client()
    cid = data['customer_id']
    customer = query(client, cid, 'SELECT customer.id, customer.descriptive_name, customer.currency_code, customer.time_zone FROM customer')[0].customer
    if customer.currency_code != 'USD' or str(customer.id) != cid:
        raise ValueError('Live account identity/currency mismatch')
    existing = query(client, cid, 'SELECT campaign.id, campaign.name, campaign.status, campaign.campaign_budget FROM campaign')
    print(json.dumps({'customer_id': cid, 'name': customer.descriptive_name, 'currency': customer.currency_code, 'timezone': customer.time_zone, 'existing_campaign_count': len(existing), 'existing_enabled_count': sum(r.campaign.status.name == 'ENABLED' for r in existing)}))
    if args.action == 'inspect':
        return
    matching = [r for r in existing if r.campaign.name == data['name']]
    if args.action == 'verify':
        if len(matching) != 1:
            raise ValueError('Expected exactly one matching campaign')
        r = matching[0].campaign
        checks = query(client, cid, f'SELECT campaign.status, campaign_budget.amount_micros, campaign_budget.reference_count FROM campaign WHERE campaign.id = {r.id}')
        if r.status.name != 'PAUSED' or checks[0].campaign_budget.amount_micros != 3_280_000 or checks[0].campaign_budget.reference_count != 1:
            raise ValueError('Live campaign pause/budget check failed')
        groups = query(client, cid, f'SELECT ad_group.id, ad_group.name, ad_group.status FROM ad_group WHERE campaign.id = {r.id}')
        ads = query(client, cid, f'SELECT ad_group_ad.status FROM ad_group_ad WHERE campaign.id = {r.id}')
        if len(groups) != 3 or len(ads) != 3 or any(x.ad_group.status.name != 'PAUSED' for x in groups) or any(x.ad_group_ad.status.name != 'PAUSED' for x in ads):
            raise ValueError('Live child pause/count check failed')
        settings = query(client, cid, f'SELECT campaign.network_settings.target_google_search, campaign.network_settings.target_search_network, campaign.network_settings.target_content_network, campaign.geo_target_type_setting.positive_geo_target_type FROM campaign WHERE campaign.id = {r.id}')[0].campaign
        if not settings.network_settings.target_google_search or settings.network_settings.target_search_network or settings.network_settings.target_content_network or settings.geo_target_type_setting.positive_geo_target_type.name != 'PRESENCE':
            raise ValueError('Network or presence targeting mismatch')
        criteria = query(client, cid, f'SELECT campaign_criterion.type, campaign_criterion.location.geo_target_constant, campaign_criterion.language.language_constant FROM campaign_criterion WHERE campaign.id = {r.id}')
        if not any(x.campaign_criterion.location.geo_target_constant == data['location'] for x in criteria) or not any(x.campaign_criterion.language.language_constant == data['language'] for x in criteria):
            raise ValueError('Location or language targeting missing')
        keywords = query(client, cid, f'SELECT ad_group_criterion.status, ad_group_criterion.negative FROM ad_group_criterion WHERE campaign.id = {r.id}')
        positive = [x for x in keywords if not x.ad_group_criterion.negative]
        if len(positive) != 24 or any(x.ad_group_criterion.status.name != 'PAUSED' for x in positive):
            raise ValueError('Keyword pause/count check failed')
        from datetime import datetime, timezone
        receipt = {'result': 'VERIFIED_PAUSED', 'verified_at': datetime.now(timezone.utc).isoformat(), 'campaign_id': str(r.id), 'customer_id': cid, 'budget_micros': 3_280_000, 'budget_cap_usd': 100, 'window_days': 30, 'budget_reference_count': 1, 'ad_groups': [x.ad_group.name for x in groups], 'ads': 3, 'positive_keywords': 24, 'country': 'United States', 'language': 'English', 'network': 'Google Search only', 'location_option': 'PRESENCE'}
        (HERE / 'live-receipt.json').write_text(json.dumps(receipt, indent=2), encoding='utf-8')
        print(json.dumps(receipt))
        return
    if matching:
        raise ValueError('Campaign name already exists; refusing duplicate creation')
    service = client.get_service('GoogleAdsService')
    operations = build(client, data)
    request = client.get_type('MutateGoogleAdsRequest')
    request.customer_id = cid
    request.mutate_operations.extend(operations)
    request.partial_failure = False
    request.validate_only = True
    service.mutate(request=request)
    print('GOOGLE_VALIDATE_ONLY_PASSED')
    if args.action == 'create-paused':
        request.validate_only = False
        service.mutate(request=request)
        print('CREATED_PAUSED; run verify for live readback')


if __name__ == '__main__':
    try:
        main()
    except GoogleAdsException as exc:
        # Error codes only: never echo request/config/token material.
        print(json.dumps({'result': 'GOOGLE_API_REJECTED', 'codes': [str(e.error_code).strip() for e in exc.failure.errors], 'request_id': exc.request_id}))
        raise SystemExit(2)
    except (GoogleAPICallError, RefreshError) as exc:
        print(json.dumps({'result': 'AUTH_OR_ACCESS_FAILED', 'type': type(exc).__name__, 'message': str(exc).split('\n')[0]}))
        raise SystemExit(2)
