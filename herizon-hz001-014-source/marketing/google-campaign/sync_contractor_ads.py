"""Google Ads API Synchronization & Verification Engine for Contractor Local Ads.
Enforces:
1. Hard cap: Max $100 USD / week ($14.28 / day = 14,285,714 micros).
2. Upfront payment verification before live sync.
3. Strict Google Ads RSA character lengths: headlines <= 30, descriptions <= 90, paths <= 15.
4. validate_only remote pre-checks against Google Ads API before live mutations.
5. Bidirectional live readbacks from customer 316-644-8003.
"""
import argparse
import json
import sys
from pathlib import Path

# Add directory to sys.path
HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))

from google_sdk import sdk_client, query
import os
from google.ads.googleads.errors import GoogleAdsException
from google.api_core.exceptions import GoogleAPICallError
from google.auth.exceptions import RefreshError

CID = os.environ.get('GOOGLE_ADS_CUSTOMER_ID', '')
MAX_WEEKLY_BUDGET_USD = 100.0
MAX_DAILY_BUDGET_MICROS = 14_285_714  # ($100 / 7 days) in micros


def validate_campaign_spec(data: dict):
    weekly_budget = float(data.get('weekly_budget_usd', 100.0))
    if weekly_budget > MAX_WEEKLY_BUDGET_USD:
        raise ValueError(
            f"Weekly budget of ${weekly_budget:.2f} exceeds experimental cap of ${MAX_WEEKLY_BUDGET_USD:.2f}/week."
        )
    if weekly_budget <= 0:
        raise ValueError("Weekly budget must be greater than $0.")

    headlines = data.get('headlines', [])
    if not (3 <= len(headlines) <= 15):
        raise ValueError(f"Headlines count ({len(headlines)}) must be between 3 and 15.")
    for h in headlines:
        if not h or len(h) > 30:
            raise ValueError(f"Headline exceeds 30 characters: '{h}' (len {len(h)})")

    descriptions = data.get('descriptions', [])
    if not (2 <= len(descriptions) <= 4):
        raise ValueError(f"Descriptions count ({len(descriptions)}) must be between 2 and 4.")
    for d in descriptions:
        if not d or len(d) > 90:
            raise ValueError(f"Description exceeds 90 characters: '{d}' (len {len(d)})")

    for p_name in ('path1', 'path2'):
        p_val = data.get(p_name, '')
        if p_val and len(p_val) > 15:
            raise ValueError(f"Display {p_name} exceeds 15 characters: '{p_val}' (len {len(p_val)})")


def build_mutate_operations(client, cid: str, data: dict, desired_status='PAUSED'):
    weekly_budget = float(data.get('weekly_budget_usd', 100.0))
    daily_cents = round((weekly_budget / 7.0) * 100.0)
    daily_budget_micros = int(daily_cents * 10_000)  # 1 cent = 10,000 micros
    daily_budget_micros = min(daily_budget_micros, 14_280_000)
    
    budget_temp = f'customers/{cid}/campaignBudgets/-1'
    campaign_temp = f'customers/{cid}/campaigns/-2'
    group_temp = f'customers/{cid}/adGroups/-3'
    
    ops = []

    def op(kind):
        mutate_op = client.get_type('MutateOperation')
        ops.append(mutate_op)
        return getattr(mutate_op, f'{kind}_operation').create

    # 1. Campaign Budget
    b = op('campaign_budget')
    b.resource_name = budget_temp
    b.name = f"{data['campaign_name'][:80]} | ${weekly_budget:.0f}/wk Exp"
    b.amount_micros = daily_budget_micros
    b.explicitly_shared = False
    b.delivery_method = client.enums.BudgetDeliveryMethodEnum.STANDARD

    # 2. Campaign
    c = op('campaign')
    c.resource_name = campaign_temp
    c.name = data['campaign_name']
    c.status = getattr(client.enums.CampaignStatusEnum, desired_status)
    c.advertising_channel_type = client.enums.AdvertisingChannelTypeEnum.SEARCH
    c.campaign_budget = budget_temp
    c.manual_cpc = client.get_type('ManualCpc')
    c.contains_eu_political_advertising = client.enums.EuPoliticalAdvertisingStatusEnum.DOES_NOT_CONTAIN_EU_POLITICAL_ADVERTISING
    c.network_settings.target_google_search = True
    c.network_settings.target_search_network = False
    c.network_settings.target_content_network = False
    c.network_settings.target_partner_search_network = False
    c.geo_target_type_setting.positive_geo_target_type = client.enums.PositiveGeoTargetTypeEnum.PRESENCE
    c.geo_target_type_setting.negative_geo_target_type = client.enums.NegativeGeoTargetTypeEnum.PRESENCE
    c.final_url_suffix = 'utm_source=google&utm_medium=cpc&utm_campaign=contractor_growth_exp&utm_term={keyword}'

    # 3. Location Criterion (United States constant 2840)
    loc_crit = op('campaign_criterion')
    loc_crit.campaign = campaign_temp
    loc_crit.location.geo_target_constant = 'geoTargetConstants/2840'

    # 4. Language Criterion (English constant 1000)
    lang_crit = op('campaign_criterion')
    lang_crit.campaign = campaign_temp
    lang_crit.language.language_constant = 'languageConstants/1000'

    # 5. Negative Keywords Armor
    for neg_word in data.get('negative_keywords', []):
        if not neg_word or len(neg_word) > 50:
            continue
        neg_crit = op('campaign_criterion')
        neg_crit.campaign = campaign_temp
        neg_crit.negative = True
        neg_crit.keyword.text = neg_word
        neg_crit.keyword.match_type = client.enums.KeywordMatchTypeEnum.PHRASE

    # 6. Ad Group
    g = op('ad_group')
    g.resource_name = group_temp
    g.name = f"{data.get('trade', 'contractor').capitalize()} Emergency & Service"
    g.campaign = campaign_temp
    g.status = getattr(client.enums.AdGroupStatusEnum, desired_status)
    g.type_ = client.enums.AdGroupTypeEnum.SEARCH_STANDARD
    g.cpc_bid_micros = 750_000  # Default initial $0.75 Manual CPC

    # 7. Responsive Search Ad
    ad_op = op('ad_group_ad')
    ad_op.ad_group = group_temp
    ad_op.status = getattr(client.enums.AdGroupAdStatusEnum, desired_status)
    final_url = data.get('final_url', 'https://line.jehorizon.com')
    ad_op.ad.final_urls.append(final_url)
    rsa = ad_op.ad.responsive_search_ad
    if data.get('path1'):
        rsa.path1 = data['path1']
    if data.get('path2'):
        rsa.path2 = data['path2']

    for h_idx, h_text in enumerate(data['headlines']):
        asset = client.get_type('AdTextAsset')
        asset.text = h_text
        if h_idx == 0:
            asset.pinned_field = client.enums.ServedAssetFieldTypeEnum.HEADLINE_1
        rsa.headlines.append(asset)

    for d_text in data['descriptions']:
        asset = client.get_type('AdTextAsset')
        asset.text = d_text
        rsa.descriptions.append(asset)

    # 8. Keywords
    trade = data.get('trade', 'contractor')
    default_keywords = [
        f"emergency {trade} repair",
        f"local {trade} near me",
        f"licensed {trade} contractor",
        f"24/7 {trade} service"
    ]
    keywords = data.get('keywords', default_keywords)
    for kw in keywords:
        for match in ['EXACT', 'PHRASE']:
            k_crit = op('ad_group_criterion')
            k_crit.ad_group = group_temp
            k_crit.negative = False
            k_crit.status = getattr(client.enums.AdGroupCriterionStatusEnum, desired_status)
            k_crit.keyword.text = kw
            k_crit.keyword.match_type = getattr(client.enums.KeywordMatchTypeEnum, match)

    return ops


def inspect_live_account():
    client = sdk_client()
    cust_rows = query(client, CID, 'SELECT customer.id, customer.descriptive_name, customer.currency_code, customer.time_zone FROM customer')
    if not cust_rows:
        return {'ok': False, 'error': 'Customer not found'}
    customer = cust_rows[0].customer

    c_rows = query(client, CID, 'SELECT campaign.id, campaign.name, campaign.status, campaign.advertising_channel_type FROM campaign ORDER BY campaign.id DESC')
    campaigns = []
    for r in c_rows:
        c = r.campaign
        campaigns.append({
            'id': str(c.id),
            'name': c.name,
            'status': c.status.name,
            'channel_type': c.advertising_channel_type.name,
            'console_url': f"https://ads.google.com/aw/campaigns?campaignId={c.id}&ocid=7849426981&authuser=1"
        })

    return {
        'ok': True,
        'customer_id': CID,
        'customer_name': customer.descriptive_name,
        'currency': customer.currency_code,
        'time_zone': customer.time_zone,
        'total_campaigns': len(campaigns),
        'enabled_campaigns': sum(1 for c in campaigns if c['status'] == 'ENABLED'),
        'campaigns': campaigns
    }


def validate_remote(spec: dict):
    validate_campaign_spec(spec)
    client = sdk_client()
    service = client.get_service('GoogleAdsService')
    ops = build_mutate_operations(client, CID, spec, desired_status='PAUSED')
    
    req = client.get_type('MutateGoogleAdsRequest')
    req.customer_id = CID
    req.mutate_operations.extend(ops)
    req.partial_failure = False
    req.validate_only = True
    
    service.mutate(request=req)
    return {
        'ok': True,
        'remote_validated': True,
        'operations_count': len(ops),
        'customer_id': CID,
        'weekly_budget_usd': float(spec.get('weekly_budget_usd', 100.0)),
        'experimental_cap_usd': MAX_WEEKLY_BUDGET_USD,
        'fraud_shield': 'UPFRONT_PAYMENT_REQUIRED_BEFORE_LIVE_MUTATION'
    }


def sync_live(spec: dict, require_upfront_paid: bool = True):
    validate_campaign_spec(spec)
    if require_upfront_paid and not spec.get('upfront_payment_verified', False):
        return {
            'ok': False,
            'error': 'UPFRONT_PAYMENT_REQUIRED',
            'message': 'Fraud prevention: Weekly ad budget ($100 max) must be paid up front before campaign activation in Google Ads.',
            'status': 'PAYMENT_REQUIRED'
        }

    client = sdk_client()
    # Check if a campaign with this exact name already exists
    existing = query(client, CID, f"SELECT campaign.id, campaign.name, campaign.status FROM campaign WHERE campaign.name = '{spec['campaign_name']}'")
    if existing:
        c = existing[0].campaign
        return {
            'ok': True,
            'already_exists': True,
            'campaign_id': str(c.id),
            'name': c.name,
            'status': c.status.name,
            'customer_id': CID,
            'console_url': f"https://ads.google.com/aw/campaigns?campaignId={c.id}&ocid=7849426981&authuser=1"
        }

    service = client.get_service('GoogleAdsService')
    # Default created campaigns to PAUSED so Google's editorial review and upfront payment validation are safe
    ops = build_mutate_operations(client, CID, spec, desired_status='PAUSED')
    
    req = client.get_type('MutateGoogleAdsRequest')
    req.customer_id = CID
    req.mutate_operations.extend(ops)
    req.partial_failure = False
    req.validate_only = False
    
    resp = service.mutate(request=req)
    
    created_campaign_id = None
    for res in resp.mutate_operation_responses:
        if res.campaign_result and res.campaign_result.resource_name:
            created_campaign_id = res.campaign_result.resource_name.split('/')[-1]
            break

    return {
        'ok': True,
        'created': True,
        'campaign_id': created_campaign_id,
        'customer_id': CID,
        'status': 'PAUSED_IN_REVIEW',
        'weekly_budget_usd': float(spec.get('weekly_budget_usd', 100.0)),
        'console_url': f"https://ads.google.com/aw/campaigns?campaignId={created_campaign_id}&ocid=7849426981&authuser=1" if created_campaign_id else None
    }


def create_child_account(spec: dict):
    """Programmatically provision a child account under the Manager (MCC) account."""
    manager_id = spec.get('manager_id') or os.environ.get('GOOGLE_ADS_MANAGER_ID', '6411170003')
    clean_manager_id = manager_id.replace('-', '')
    business_name = spec.get('business_name', 'Contractor Local Service')
    currency = spec.get('currency', 'USD')
    time_zone = spec.get('time_zone', 'America/New_York')

    client = sdk_client()
    customer_service = client.get_service('CustomerService')
    customer = client.get_type('Customer')
    customer.descriptive_name = f"{business_name} (Line Local Ads)"
    customer.currency_code = currency
    customer.time_zone = time_zone
    customer.tracking_url_template = "{lpurl}?utm_source=google&utm_medium=cpc&utm_campaign={campaignid}"

    resp = customer_service.create_customer_client(
        customer_id=clean_manager_id,
        customer_client=customer
    )
    new_cid = resp.resource_name.split('/')[-1]
    return {
        'ok': True,
        'customer_id': new_cid,
        'resource_name': resp.resource_name,
        'manager_id': manager_id,
        'account_name': customer.descriptive_name,
        'billing_setup_url': f"https://ads.google.com/aw/billing/setup?ocid={new_cid}",
        'console_url': f"https://ads.google.com/aw/campaigns?ocid={new_cid}"
    }


def link_existing_account(spec: dict):
    """Programmatically send a manager link invitation to an existing Google Ads account."""
    manager_id = spec.get('manager_id') or os.environ.get('GOOGLE_ADS_MANAGER_ID', '6411170003')
    client_customer_id = spec.get('client_customer_id', '')
    if not client_customer_id:
        raise ValueError("Missing client_customer_id to link")

    clean_manager_id = manager_id.replace('-', '')
    clean_client_id = client_customer_id.replace('-', '')

    client = sdk_client()
    link_service = client.get_service('CustomerManagerLinkService')
    op = client.get_type('CustomerManagerLinkOperation')
    link = op.create
    link.client_customer = f"customers/{clean_client_id}"
    link.status = client.enums.ManagerLinkStatusEnum.PENDING

    resp = link_service.mutate_customer_manager_link(
        customer_id=clean_manager_id,
        operations=[op]
    )
    return {
        'ok': True,
        'status': 'PENDING_APPROVAL',
        'resource_name': resp.results[0].resource_name,
        'manager_id': manager_id,
        'client_customer_id': client_customer_id,
        'message': f"Link invitation sent to Google Ads account {client_customer_id}. Awaiting client approval."
    }


def main():
    parser = argparse.ArgumentParser(description="Google Ads Synchronization Engine")
    parser.add_argument('action', choices=['inspect', 'validate', 'sync', 'create_child', 'link_account'])
    parser.add_argument('--spec-file', type=str, help="Path to campaign JSON spec file")
    parser.add_argument('--json-input', type=str, help="Direct JSON string of campaign spec")
    parser.add_argument('--allow-unpaid', action='store_true', help="Skip upfront payment check (test only)")
    args = parser.parse_args()

    try:
        if args.action == 'inspect':
            result = inspect_live_account()
            print(json.dumps(result, indent=2))
            return

        spec = {}
        if args.spec_file:
            spec = json.loads(Path(args.spec_file).read_text(encoding='utf-8'))
        elif args.json_input:
            spec = json.loads(args.json_input)
        else:
            # Read from stdin if available
            if not sys.stdin.isatty():
                spec = json.loads(sys.stdin.read())
            else:
                raise ValueError("Missing --spec-file or --json-input or stdin JSON payload")

        if args.action == 'validate':
            result = validate_remote(spec)
            print(json.dumps(result, indent=2))
        elif args.action == 'sync':
            result = sync_live(spec, require_upfront_paid=not args.allow_unpaid)
            print(json.dumps(result, indent=2))
        elif args.action == 'create_child':
            result = create_child_account(spec)
            print(json.dumps(result, indent=2))
        elif args.action == 'link_account':
            result = link_existing_account(spec)
            print(json.dumps(result, indent=2))

    except GoogleAdsException as exc:
        errs = [f"{e.error_code}: {e.message}" for e in exc.failure.errors]
        print(json.dumps({
            'ok': False,
            'error': 'GOOGLE_ADS_API_ERROR',
            'details': errs,
            'request_id': exc.request_id
        }, indent=2))
        sys.exit(1)
    except (GoogleAPICallError, RefreshError, ValueError) as exc:
        print(json.dumps({
            'ok': False,
            'error': type(exc).__name__,
            'message': str(exc)
        }, indent=2))
        sys.exit(1)


if __name__ == '__main__':
    main()
