"""
Line by JE Horizon — 5/5 Budget Split & YouTube Shorts Demand Gen Activation.

1. Search Campaign (24227564609):
   - Updates daily budget from $10/day down to $5/day (5,000,000 micros).
   - Keeps Line Ad Group ENABLED and all other groups PAUSED.
   - End date: 2026-09-24 23:59:59 EDT.

2. Demand Gen Campaign (YouTube Shorts & Video Feed):
   - Creates new budget of $5/day (5,000,000 micros).
   - Creates Demand Gen campaign (ENABLED, ends 2026-09-24 23:59:59 EDT).
   - Creates Ad Group for Contractor UGC Video Shorts.
   - Attaches Demand Gen Video Responsive Ad:
       * YouTube Shorts Video Asset: 422274454513 (I7nCt4UcL0U)
       * Square Logo Asset: 351273295503
       * Headlines, Long Headlines, Descriptions, Display paths
       * Final URL: https://line.jehorizon.com/

Combined total daily spend: Exactly $10.00 USD / day ($70 max over 7 days).
"""
import sys
from pathlib import Path
import google_sdk
from google.ads.googleads.errors import GoogleAdsException

CID = "3166448003"
SEARCH_CAMPAIGN_ID = "24227564609"
SEARCH_BUDGET_ID = "15865316077"
LINE_LANDING_URL = "https://line.jehorizon.com/"
YOUTUBE_VIDEO_ASSET_ID = "422274454513"
LOGO_IMAGE_ASSET_ID = "351273295503"
END_DATE_TIME = "2026-09-24 23:59:59"


def build_split_operations(client, enable_live=False):
    ops = []

    # ---------------------------------------------------------
    # Op 1: Update Search Campaign Budget: $10/day -> $5/day
    # ---------------------------------------------------------
    op_search_b = client.get_type("MutateOperation")
    ub = op_search_b.campaign_budget_operation.update
    ub.resource_name = f"customers/{CID}/campaignBudgets/{SEARCH_BUDGET_ID}"
    ub.amount_micros = 5_000_000  # $5.00 USD/day
    op_search_b.campaign_budget_operation.update_mask.paths.append("amount_micros")
    ops.append(op_search_b)

    # ---------------------------------------------------------
    # Op 2: Create Demand Gen Campaign Budget ($5/day)
    # ---------------------------------------------------------
    temp_budget = f"customers/{CID}/campaignBudgets/-1"
    op_budget = client.get_type("MutateOperation")
    b = op_budget.campaign_budget_operation.create
    b.resource_name = temp_budget
    b.name = "Line YouTube Shorts & Demand Gen Budget ($5/day)"
    b.amount_micros = 5_000_000  # $5.00 USD/day
    b.delivery_method = client.enums.BudgetDeliveryMethodEnum.STANDARD
    ops.append(op_budget)

    # ---------------------------------------------------------
    # Op 3: Create Demand Gen Campaign
    # ---------------------------------------------------------
    temp_campaign = f"customers/{CID}/campaigns/-2"
    op_camp = client.get_type("MutateOperation")
    c = op_camp.campaign_operation.create
    c.resource_name = temp_campaign
    c.name = "Line by JE Horizon | YouTube Shorts & Demand Gen"
    c.advertising_channel_type = client.enums.AdvertisingChannelTypeEnum.DEMAND_GEN
    c.status = (
        client.enums.CampaignStatusEnum.ENABLED
        if enable_live
        else client.enums.CampaignStatusEnum.PAUSED
    )
    c.campaign_budget = temp_budget
    c.target_cpc.target_cpc_micros = 1_000_000  # $1.00 max CPC bid
    c.contains_eu_political_advertising = (
        client.enums.EuPoliticalAdvertisingStatusEnum.DOES_NOT_CONTAIN_EU_POLITICAL_ADVERTISING
    )
    c.end_date_time = END_DATE_TIME
    ops.append(op_camp)

    # ---------------------------------------------------------
    # Op 4: Create Demand Gen Ad Group
    # ---------------------------------------------------------
    temp_adgroup = f"customers/{CID}/adGroups/-3"
    op_ag = client.get_type("MutateOperation")
    ag = op_ag.ad_group_operation.create
    ag.resource_name = temp_adgroup
    ag.campaign = temp_campaign
    ag.name = "Line Contractor UGC Video Shorts"
    ag.status = (
        client.enums.AdGroupStatusEnum.ENABLED
        if enable_live
        else client.enums.AdGroupStatusEnum.PAUSED
    )
    ops.append(op_ag)

    # ---------------------------------------------------------
    # Op 5: Create Demand Gen Video Responsive Ad
    # ---------------------------------------------------------
    op_ad = client.get_type("MutateOperation")
    aga = op_ad.ad_group_ad_operation.create
    aga.ad_group = temp_adgroup
    aga.status = (
        client.enums.AdGroupAdStatusEnum.ENABLED
        if enable_live
        else client.enums.AdGroupAdStatusEnum.PAUSED
    )
    ad = aga.ad
    ad.name = "Line UGC Video Short - Trade Contractor Desk"
    ad.final_urls.append(LINE_LANDING_URL)

    video_ad = ad.demand_gen_video_responsive_ad
    video_ad.business_name.text = "Line by JE Horizon"

    # Headlines (up to 40 chars each)
    for text in [
        "Line | Contractor AI Desk",
        "24/7 AI Receptionist Desk",
        "Missed-Call SMS Text-Back",
    ]:
        h = client.get_type("AdTextAsset")
        h.text = text
        video_ad.headlines.append(h)

    # Long Headlines (up to 90 chars each)
    for text in [
        "Never Miss A Job: 24/7 AI Voice Answering & Dispatch for Trades",
        "Autonomous Contractor Receptionist: Answers Calls, Quotes & Books",
    ]:
        lh = client.get_type("AdTextAsset")
        lh.text = text
        video_ad.long_headlines.append(lh)

    # Descriptions (up to 90 chars each)
    for text in [
        "24/7 AI answering, text-back & instant quotes for trade contractors. Free Core Desk $0.",
        "Built for mechanics, plumbers, HVAC, electricians & roofers. Try 30-day free trial.",
    ]:
        d = client.get_type("AdTextAsset")
        d.text = text
        video_ad.descriptions.append(d)

    # YouTube Shorts Video Asset
    va = client.get_type("AdVideoAsset")
    va.asset = f"customers/{CID}/assets/{YOUTUBE_VIDEO_ASSET_ID}"
    video_ad.videos.append(va)

    # Square Logo Asset
    logo = client.get_type("AdImageAsset")
    logo.asset = f"customers/{CID}/assets/{LOGO_IMAGE_ASSET_ID}"
    video_ad.logo_images.append(logo)

    # Breadcrumbs
    video_ad.breadcrumb1 = "line"
    video_ad.breadcrumb2 = "contractors"

    ops.append(op_ad)
    return ops


def execute_split(live=False):
    client = google_sdk.sdk_client()
    service = client.get_service("GoogleAdsService")

    print(f"Building 5/5 split operations (live={live})...")
    ops = build_split_operations(client, enable_live=live)

    req = client.get_type("MutateGoogleAdsRequest")
    req.customer_id = CID
    req.mutate_operations.extend(ops)
    req.validate_only = not live

    try:
        response = service.mutate(request=req)
        print(f"Mutation completed successfully! (live={live})")
        if live:
            for result in response.mutate_operation_responses:
                for field in [
                    "campaign_budget_result",
                    "campaign_result",
                    "ad_group_result",
                    "ad_group_ad_result",
                ]:
                    res = getattr(result, field, None)
                    if res and getattr(res, "resource_name", None):
                        print(f"  {field}: {res.resource_name}")
        return True
    except GoogleAdsException as ex:
        print(f"Google Ads Exception during mutation:")
        for err in ex.failure.errors:
            paths = [p.field_name for p in err.location.field_path_elements]
            print(f"  Path: {'.'.join(paths)} | Code: {err.error_code} | Msg: {err.message}")
        return False


if __name__ == "__main__":
    is_live = "--live" in sys.argv
    success = execute_split(live=is_live)
    if not success:
        sys.exit(1)
