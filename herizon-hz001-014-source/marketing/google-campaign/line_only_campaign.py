"""Move Line onto its own US campaign so Google stops calling it not eligible.

The mixed campaign stays paused, which pauses FilePerch, PyRe, Wittlet, and
Qovaryx inside it. The store campaign is untouched. Enabled spend stays
$1 Line + $2.28 Store.
"""
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from google.protobuf import field_mask_pb2
from google_sdk import sdk_client

CID = "3166448003"
OLD = "24227564609"
STORE = "24271230870"
END = "2026-10-22 23:59:59"
URL = "https://line.jehorizon.com/"
HEADLINES = [
    "Line by JE Horizon", "Autonomous AI Contractor Desk", "24/7 AI Voice Receptionist",
    "Missed-Call SMS Text-Back", "Free Core Desk CRM $0", "Contractor CRM & Dispatch",
    "Automated Price Book Quotes", "Built for Trade Contractors", "Plumbing HVAC Roofers Auto",
    "Instant Homeowner Booking", "Replace Costly Office Staff", "Never Miss Another Lead",
    "Google Calendar Sync", "Try Starter or Pro Free", "Legal 10DLC Carrier Texting",
]
DESCRIPTIONS = [
    "24/7 AI voice answering, missed-call SMS & dispatch CRM. Free Core Desk $0 forever.",
    "Replace costly office staff. AI receptionist answers in 2 rings and qualifies your leads.",
    "Auto-quotes from your price book, syncs Google Calendar & dispatches. 30-day free trial.",
    "Built for plumbers, HVAC techs, electricians, roofers, mechanics & all service trades.",
]
KEYWORDS = [
    "contractor crm software", "missed call text back contractor", "hvac receptionist software",
    "ai receptionist for contractors", "contractor answering service ai", "plumbing business crm",
    "electrical contractor software", "handyman scheduling software", "service business dispatch software",
]


def mask(*paths):
    return field_mask_pb2.FieldMask(paths=list(paths))


def main():
    for text in HEADLINES:
        if len(text) > 30:
            raise SystemExit(text)
    for text in DESCRIPTIONS:
        if len(text) > 90:
            raise SystemExit(text)
    client = sdk_client()
    svc = client.get_service("GoogleAdsService")
    ops = []

    def add(kind):
        op = client.get_type("MutateOperation")
        ops.append(op)
        return getattr(op, kind + "_operation")

    pause = add("campaign")
    pause.update.resource_name = f"customers/{CID}/campaigns/{OLD}"
    pause.update.status = client.enums.CampaignStatusEnum.PAUSED
    client.copy_from(pause.update_mask, mask("status"))

    budget_r = f"customers/{CID}/campaignBudgets/-1"
    campaign_r = f"customers/{CID}/campaigns/-2"
    group_r = f"customers/{CID}/adGroups/-3"
    b = add("campaign_budget").create
    b.resource_name = budget_r
    b.name = "JE Horizon Line US | USD1 | through 2026-10-22"
    b.amount_micros = 1_000_000
    b.explicitly_shared = False
    b.delivery_method = client.enums.BudgetDeliveryMethodEnum.STANDARD
    c = add("campaign").create
    c.resource_name = campaign_r
    c.name = "JE Horizon | Line US only | through 2026-10-22"
    c.status = client.enums.CampaignStatusEnum.ENABLED
    c.advertising_channel_type = client.enums.AdvertisingChannelTypeEnum.SEARCH
    c.campaign_budget = budget_r
    c.manual_cpc = client.get_type("ManualCpc")
    c.contains_eu_political_advertising = client.enums.EuPoliticalAdvertisingStatusEnum.DOES_NOT_CONTAIN_EU_POLITICAL_ADVERTISING
    c.network_settings.target_google_search = True
    c.network_settings.target_search_network = False
    c.network_settings.target_content_network = False
    c.network_settings.target_partner_search_network = False
    c.geo_target_type_setting.positive_geo_target_type = client.enums.PositiveGeoTargetTypeEnum.PRESENCE
    c.end_date_time = END
    c.final_url_suffix = "utm_source=google&utm_medium=cpc&utm_campaign=line_us"
    loc = add("campaign_criterion").create
    loc.campaign = campaign_r
    loc.location.geo_target_constant = "geoTargetConstants/2840"
    lang = add("campaign_criterion").create
    lang.campaign = campaign_r
    lang.language.language_constant = "languageConstants/1000"
    g = add("ad_group").create
    g.resource_name = group_r
    g.name = "Line by JE Horizon | US"
    g.campaign = campaign_r
    g.status = client.enums.AdGroupStatusEnum.ENABLED
    g.type_ = client.enums.AdGroupTypeEnum.SEARCH_STANDARD
    g.cpc_bid_micros = 400_000
    ad = add("ad_group_ad").create
    ad.ad_group = group_r
    ad.status = client.enums.AdGroupAdStatusEnum.ENABLED
    ad.ad.final_urls.append(URL)
    rsa = ad.ad.responsive_search_ad
    rsa.path1 = "line"
    rsa.path2 = "contractors"
    for text in HEADLINES:
        asset = client.get_type("AdTextAsset")
        asset.text = text
        rsa.headlines.append(asset)
    for text in DESCRIPTIONS:
        asset = client.get_type("AdTextAsset")
        asset.text = text
        rsa.descriptions.append(asset)
    for term in KEYWORDS:
        k = add("ad_group_criterion").create
        k.ad_group = group_r
        k.status = client.enums.AdGroupCriterionStatusEnum.ENABLED
        k.keyword.text = term
        k.keyword.match_type = client.enums.KeywordMatchTypeEnum.PHRASE

    req = client.get_type("MutateGoogleAdsRequest")
    req.customer_id = CID
    req.mutate_operations.extend(ops)
    req.partial_failure = False
    svc.mutate(request=req)

    final = list(svc.search(customer_id=CID, query="""
        SELECT campaign.id, campaign.name, campaign.status, campaign.primary_status,
               campaign.primary_status_reasons, campaign_budget.amount_micros
        FROM campaign WHERE campaign.status != 'REMOVED'
    """))
    enabled = 0
    for row in final:
        if row.campaign.status.name == "ENABLED":
            enabled += row.campaign_budget.amount_micros
        print(row.campaign.id, row.campaign.status.name, row.campaign.primary_status.name,
              list(row.campaign.primary_status_reasons), row.campaign_budget.amount_micros, row.campaign.name[:70])
    print("enabled_daily_usd", enabled / 1_000_000)
    if enabled != 3_280_000:
        raise SystemExit("enabled daily total is not $3.28")


if __name__ == "__main__":
    main()
