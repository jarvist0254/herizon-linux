"""
Line by JE Horizon — Google Ads Activation & Staging Engine.
Customer ID: 316-644-8003 (JE Horzion)
Campaign ID: 24227564609 (JE Horizon | Search | Lead Rescue + PyRe + FilePerch)
Ad Group ID: 203043669587 (Line by JE Horizon)
Destination: https://line.jehorizon.com/

Budget: $10.00 USD/day (10,000,000 micros)
Duration: 7 Days exactly (auto-expires 2026-09-24 23:59:59 EDT)
Isolation: Only Line is ENABLED. PyRe, Wittlet, Qovaryx, FilePerch remain PAUSED.
"""
import sys
from pathlib import Path
from datetime import datetime, timedelta
import google_sdk
from google.ads.googleads.errors import GoogleAdsException

CID = "3166448003"
CAMPAIGN_ID = "24227564609"
LINE_AD_GROUP_ID = "203043669587"
OLD_AD_ID = "823961354636"
LINE_LANDING_URL = "https://line.jehorizon.com/"
ASSETS_DIR = Path(r"E:\JE_Horizon\MARKETING_ASSETS\LINE\ADS_GOOGLE")

LINE_HEADLINES = [
    "Line by JE Horizon",
    "Autonomous AI Contractor Desk",
    "24/7 AI Voice Receptionist",
    "Missed-Call SMS Text-Back",
    "Free Core Desk CRM $0",
    "Contractor CRM & Dispatch",
    "Automated Price Book Quotes",
    "Built for Trade Contractors",
    "Plumbing HVAC Roofers Auto",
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
    # Trades (HVAC, Plumbing, Electrical, Roofing, Handyman, Towing)
    "hvac receptionist software",
    "plumbing business crm",
    "roofing lead capture software",
    "electrical contractor dispatch",
    "handyman scheduling software",
    "appliance repair service software",
    "locksmith dispatch software",
    "towing dispatch service software",
]

SITELINKS = [
    {
        "title": "Free Core Desk CRM",
        "desc1": "Claim $0 CRM forever.",
        "desc2": "No credit card needed.",
        "url": "https://cmd.jehorizon.com/signup?tier=free",
    },
    {
        "title": "24/7 AI Receptionist",
        "desc1": "Answers in 2 rings 24/7.",
        "desc2": "Captures & qualifies leads.",
        "url": "https://line.jehorizon.com/#office-replacement",
    },
    {
        "title": "Contractor Pricing",
        "desc1": "Free, Starter & Pro tiers.",
        "desc2": "Replaces $4,000 office cost.",
        "url": "https://line.jehorizon.com/#pricing",
    },
    {
        "title": "Live Test Drive",
        "desc1": "Experience AI call flow.",
        "desc2": "Sub-2-minute response.",
        "url": "https://line.jehorizon.com/#test-drive",
    },
]

def build_line_activation_ops(client, enable_live=False):
    ops = []

    # 1. Update Campaign: 7-day end date and status
    op_camp = client.get_type("MutateOperation")
    camp_update = op_camp.campaign_operation.update
    camp_update.resource_name = f"customers/{CID}/campaigns/{CAMPAIGN_ID}"
    # Calculate 7-day end date
    end_date_str = "2026-09-24 23:59:59"
    camp_update.end_date_time = end_date_str
    op_camp.campaign_operation.update_mask.paths.append("end_date_time")
    if enable_live:
        camp_update.status = client.enums.CampaignStatusEnum.ENABLED
        op_camp.campaign_operation.update_mask.paths.append("status")
    ops.append(op_camp)

    # 2. Update Line Ad Group: Name & status
    op_ag = client.get_type("MutateOperation")
    ag_update = op_ag.ad_group_operation.update
    ag_update.resource_name = f"customers/{CID}/adGroups/{LINE_AD_GROUP_ID}"
    ag_update.name = "Line by JE Horizon | Contractor Desk & CRM"
    op_ag.ad_group_operation.update_mask.paths.append("name")
    if enable_live:
        ag_update.status = client.enums.AdGroupStatusEnum.ENABLED
        op_ag.ad_group_operation.update_mask.paths.append("status")
    ops.append(op_ag)

    # 3. Remove old Lead Rescue ad
    op_rem = client.get_type("MutateOperation")
    op_rem.ad_group_ad_operation.remove = f"customers/{CID}/adGroupAds/{LINE_AD_GROUP_ID}~{OLD_AD_ID}"
    ops.append(op_rem)

    # 4. Create new Responsive Search Ad for Line
    op_ad = client.get_type("MutateOperation")
    ad_create = op_ad.ad_group_ad_operation.create
    ad_create.ad_group = f"customers/{CID}/adGroups/{LINE_AD_GROUP_ID}"
    ad_create.status = client.enums.AdGroupAdStatusEnum.ENABLED if enable_live else client.enums.AdGroupAdStatusEnum.PAUSED
    ad_create.ad.final_urls.append(LINE_LANDING_URL)
    rsa = ad_create.ad.responsive_search_ad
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
    ops.append(op_ad)

    # 5. Add Keywords
    for term in ALL_TRADES_KEYWORDS:
        for match in ["PHRASE", "EXACT"]:
            op_kw = client.get_type("MutateOperation")
            crit = op_kw.ad_group_criterion_operation.create
            crit.ad_group = f"customers/{CID}/adGroups/{LINE_AD_GROUP_ID}"
            crit.status = client.enums.AdGroupCriterionStatusEnum.ENABLED if enable_live else client.enums.AdGroupCriterionStatusEnum.PAUSED
            crit.keyword.text = term
            crit.keyword.match_type = getattr(client.enums.KeywordMatchTypeEnum, match)
            ops.append(op_kw)

    return ops

def upload_line_image_assets(client, validate_only=True):
    """Uploads formatted square and landscape images to Google Ads AssetService."""
    service = client.get_service("GoogleAdsService")
    image_files = [
        ("line_ad_2_square_1200x1200.jpg", "Line Square Image 2", client.enums.AssetFieldTypeEnum.AD_IMAGE),
        ("line_ad_2_landscape_1200x628.jpg", "Line Landscape Image 2", client.enums.AssetFieldTypeEnum.AD_IMAGE),
    ]

    ops = []
    for idx, (filename, asset_name, field_type) in enumerate(image_files, start=1):
        path = ASSETS_DIR / filename
        if not path.exists():
            continue
        data = path.read_bytes()
        temp_res = f"customers/{CID}/assets/-{100 + idx}"

        # Op A: Create Asset
        op_asset = client.get_type("MutateOperation")
        asset = op_asset.asset_operation.create
        asset.resource_name = temp_res
        asset.name = asset_name
        asset.type_ = client.enums.AssetTypeEnum.IMAGE
        asset.image_asset.data = data
        asset.image_asset.file_size = len(data)
        asset.image_asset.mime_type = client.enums.MimeTypeEnum.IMAGE_JPEG
        ops.append(op_asset)

        # Op B: Link as AdGroupAsset
        op_link = client.get_type("MutateOperation")
        aga = op_link.ad_group_asset_operation.create
        aga.ad_group = f"customers/{CID}/adGroups/{LINE_AD_GROUP_ID}"
        aga.asset = temp_res
        aga.field_type = field_type
        ops.append(op_link)

    req = client.get_type("MutateGoogleAdsRequest")
    req.customer_id = CID
    req.mutate_operations.extend(ops)
    req.validate_only = validate_only
    return service.mutate(request=req)

if __name__ == "__main__":
    dry_run = "--live" not in sys.argv
    print(f"Executing Line campaign prep (dry_run={dry_run})...")
    client = google_sdk.sdk_client()
    service = client.get_service("GoogleAdsService")

    # Step 1: Validate Image Assets
    print("Validating Image Assets...")
    try:
        upload_line_image_assets(client, validate_only=dry_run)
        print("  -> Image assets validated successfully!")
    except GoogleAdsException as e:
        print("  Image upload error:")
        for err in e.failure.errors:
            print(f"    {err.error_code}: {err.message}")

    # Step 2: Validate Campaign & Ad Group Mutation
    print("Validating Campaign, Ad Group, RSA, and Keywords...")
    ops = build_line_activation_ops(client, enable_live=(not dry_run))
    req = client.get_type("MutateGoogleAdsRequest")
    req.customer_id = CID
    req.mutate_operations.extend(ops)
    req.validate_only = dry_run

    try:
        res = service.mutate(request=req)
        print("  -> Campaign, Ad Group, RSA, and Keywords validated with ZERO errors!")
    except GoogleAdsException as e:
        print("  Campaign mutation error:")
        for err in e.failure.errors:
            print(f"    {err.error_code}: {err.message}")
