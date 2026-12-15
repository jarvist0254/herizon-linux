"""
Line by JE Horizon Google Ads Staging & Asset Preparation Tool.
Target: Lead Rescue | Contractor Follow-up (Ad Group ID: 203043669587, Campaign: 24227564609)
Rebranded to: Line by JE Horizon — Autonomous AI Back-Office & CRM for Contractors
Customer ID: 316-644-8003 (JE Horzion)
Destination: https://line.jehorizon.com/

STRICT SAFETY:
- All assets, ads, criteria, and campaigns remain strictly PAUSED.
- By default, performs dry-run / validate_only checks.
"""
import sys
import json
from google_sdk import sdk_client, query
from google.ads.googleads.errors import GoogleAdsException

CID = "3166448003"
CAMPAIGN_ID = "24227564609"
AD_GROUP_ID = "203043669587"
LINE_LANDING_URL = "https://line.jehorizon.com/"

LINE_HEADLINES = [
    "Line by JE Horizon",
    "Autonomous AI Contractor Desk",
    "24/7 AI Voice Receptionist",
    "Missed-Call SMS Text-Back",
    "Free Core Desk CRM ($0)",
    "Contractor CRM & Dispatch",
    "Automated Price Book Quotes",
    "Built for Trade Contractors",
    "Plumbing, HVAC, Roofers, Auto",
    "Instant Homeowner Booking",
    "Replace Costly Office Staff",
    "Never Miss Another Lead",
    "Google Calendar Sync",
    "Try Starter or Pro Free",
    "Legal 10DLC Carrier Texting",
]

LINE_DESCRIPTIONS = [
    "24/7 AI voice answering, missed-call SMS & dispatch CRM. Free Core Desk $0 forever.",
    "Replace costly office staff. AI receptionist answers in 2 rings and qualifies your leads.",
    "Auto-quotes from your price book, syncs Google Calendar & dispatches. 30-day free trial.",
    "Built for plumbers, HVAC techs, electricians, roofers, mechanics & all service trades.",
]

ALL_TRADES_KEYWORDS = [
    # Universal Contractor & Blue Collar
    "contractor crm software",
    "missed call text back contractor",
    "contractor answering service ai",
    "blue collar business software",
    "ai receptionist for contractors",
    "contractor lead follow up tool",
    "service business dispatch software",
    # Mechanics & Auto Repair
    "auto repair shop crm",
    "mobile mechanic software",
    "mechanic customer follow up",
    "auto shop answering service",
    # Trades (HVAC, Plumbing, Electrical, Roofing, Handyman)
    "hvac receptionist software",
    "plumbing business crm",
    "roofing lead capture software",
    "electrical contractor dispatch",
    "handyman scheduling software",
    "appliance repair service software",
    "locksmith dispatch software",
    "towing dispatch service software",
]

def stage_line_creative(client, validate_only=True):
    ad_group_resource = f"customers/{CID}/adGroups/{AD_GROUP_ID}"
    ops = []

    # 1. Responsive Search Ad with Line Landing Page
    op = client.get_type("MutateOperation")
    ad_op = op.ad_group_ad_operation.create
    ad_op.ad_group = ad_group_resource
    ad_op.status = client.enums.AdGroupAdStatusEnum.PAUSED
    ad_op.ad.final_urls.append(LINE_LANDING_URL)
    rsa = ad_op.ad.responsive_search_ad
    rsa.path1 = "line"
    rsa.path2 = "contractors"

    for h in LINE_HEADLINES:
        a = client.get_type("AdTextAsset")
        a.text = h
        rsa.headlines.append(a)

    for d in LINE_DESCRIPTIONS:
        a = client.get_type("AdTextAsset")
        a.text = d
        rsa.descriptions.append(a)

    ops.append(op)

    # 2. Add Universal & Trade Keywords
    for term in ALL_TRADES_KEYWORDS:
        for match in ["EXACT", "PHRASE"]:
            op_kw = client.get_type("MutateOperation")
            crit_op = op_kw.ad_group_criterion_operation.create
            crit_op.ad_group = ad_group_resource
            crit_op.status = client.enums.AdGroupCriterionStatusEnum.PAUSED
            crit_op.keyword.text = term
            crit_op.keyword.match_type = getattr(client.enums.KeywordMatchTypeEnum, match)
            ops.append(op_kw)

    req = client.get_type("MutateGoogleAdsRequest")
    req.customer_id = CID
    req.mutate_operations.extend(ops)
    req.partial_failure = False
    req.validate_only = validate_only

    service = client.get_service("GoogleAdsService")
    res = service.mutate(request=req)
    return res

if __name__ == "__main__":
    print(f"Connecting to Google Ads customer {CID} for Line ad group...")
    c = sdk_client()
    try:
        stage_line_creative(c, validate_only=True)
        print("LINE_GOOGLE_ADS_STAGING_VALIDATED: All Line copy, https://line.jehorizon.com/ URL, and 38 trade keywords validated successfully with zero errors!")
    except GoogleAdsException as exc:
        print("Validation failed:")
        for e in exc.failure.errors:
            print(f"  {e.error_code}: {e.message}")
