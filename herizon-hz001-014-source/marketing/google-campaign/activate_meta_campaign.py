"""
Line by JE Horizon — Meta Ads Activation & Google Ads Pause Engine.

1. Updates Meta Campaign (120257903153680779) under JE Horizon LLC:
   - Budget: $10.00 USD / day (1000 cents)
   - Auto-stops: 2026-09-24T23:59:59-0400 (7-day duration, $70 cap)
   - Status: ACTIVE
   - Ad Set: Target blue-collar contractors (Plumbing, HVAC, Electrical, Roofing, Mechanics, Construction)
   - Ads: ACTIVE (Image & Video ads pointing to https://line.jehorizon.com/)

2. Pauses Google Ads Search Campaign (24227564609) to avoid double-spend.
"""
import sys
import json
import requests
from pathlib import Path
from dotenv import dotenv_values
import google_sdk
from google.ads.googleads.errors import GoogleAdsException

# Meta Config
META_ACCOUNT_ID = "act_2340128446216013"
META_PAGE_ID = "886704671198771"
META_CAMPAIGN_ID = "120257903153680779"
META_ADSET_ID = "120257903153920779"
SECRETS_PATH = Path("D:/project_cold/auton dropshipper/fly_secrets.env")

# Google Ads Config
GOOGLE_CID = "3166448003"
GOOGLE_CAMPAIGN_ID = "24227564609"


def activate_meta():
    secrets = dotenv_values(SECRETS_PATH)
    token = secrets.get("META_ACCESS_TOKEN")
    if not token:
        raise ValueError("Missing META_ACCESS_TOKEN in fly_secrets.env")

    print(f"Connecting to Meta Graph API for Account: {META_ACCOUNT_ID}...")

    # 1. Update Ad Set targeting for Contractors & Trades
    contractor_targeting = {
        "geo_locations": {
            "countries": ["US"],
            "location_types": ["home", "recent"],
        },
        "age_min": 21,
        "age_max": 65,
        "flexible_spec": [
            {
                "interests": [
                    {"id": "6003009740281", "name": "Roofing Contractor"},
                    {"id": "6803923102411", "name": "Construction services and organizations"},
                    {"id": "6003469754863", "name": "Plumbing"},
                    {"id": "6003021624293", "name": "HVAC"},
                    {"id": "6003058312407", "name": "Mechanic"},
                    {"id": "6003234413249", "name": "Home improvement"},
                ],
                "work_positions": [
                    {"id": "109551855731369", "name": "General contractor"},
                    {"id": "110626045625932", "name": "Electrical contractor"},
                    {"id": "108176195869636", "name": "Plumber"},
                    {"id": "103765306328239", "name": "Electrician"},
                ],
            }
        ],
        "targeting_automation": {
            "advantage_audience": 1,
        },
    }

    print("  -> Updating Ad Set contractor targeting...")
    r_target = requests.post(
        f"https://graph.facebook.com/v20.0/{META_ADSET_ID}",
        data={
            "targeting": json.dumps(contractor_targeting),
            "status": "ACTIVE",
            "access_token": token,
        },
    )
    if r_target.status_code != 200:
        print("  Targeting update error:", r_target.json())
        return False
    print("  -> Ad Set updated and ACTIVE!")

    # 2. Update Campaign: ACTIVE, $10/day budget, 7-day stop time
    print("  -> Setting Meta Campaign to ACTIVE ($10.00/day, 7-day hard stop)...")
    r_camp = requests.post(
        f"https://graph.facebook.com/v20.0/{META_CAMPAIGN_ID}",
        data={
            "status": "ACTIVE",
            "daily_budget": "1000",
            "stop_time": "2026-09-24T23:59:59-0400",
            "access_token": token,
        },
    )
    if r_camp.status_code != 200:
        print("  Campaign update error:", r_camp.json())
        return False
    print("  -> Meta Campaign is ACTIVE!")

    # 3. Update all Ads under this campaign to ACTIVE
    print("  -> Activating all Ads under campaign...")
    r_ads = requests.get(
        f"https://graph.facebook.com/v20.0/{META_CAMPAIGN_ID}/ads",
        params={"fields": "id,name,status", "access_token": token},
    )
    ads = r_ads.json().get("data", [])
    for ad in ads:
        ad_id = ad["id"]
        ad_name = ad.get("name", "Ad")
        r_ad = requests.post(
            f"https://graph.facebook.com/v20.0/{ad_id}",
            data={"status": "ACTIVE", "access_token": token},
        )
        print(f"     Ad {ad_id} ({ad_name}): {r_ad.json().get('success', False)}")

    return True


def pause_google_ads():
    print(f"\nPausing Google Ads Campaign {GOOGLE_CAMPAIGN_ID}...")
    client = google_sdk.sdk_client()
    service = client.get_service("GoogleAdsService")

    op = client.get_type("MutateOperation")
    camp = op.campaign_operation.update
    camp.resource_name = f"customers/{GOOGLE_CID}/campaigns/{GOOGLE_CAMPAIGN_ID}"
    camp.status = client.enums.CampaignStatusEnum.PAUSED
    op.campaign_operation.update_mask.paths.append("status")

    req = client.get_type("MutateGoogleAdsRequest")
    req.customer_id = GOOGLE_CID
    req.mutate_operations.append(op)

    try:
        service.mutate(request=req)
        print("  -> Google Ads Campaign 24227564609 is now PAUSED (0 spend)!")
        return True
    except GoogleAdsException as ex:
        print("  Error pausing Google Ads:")
        for err in ex.failure.errors:
            print(f"    {err.error_code}: {err.message}")
        return False


if __name__ == "__main__":
    print("=== ACTIVATING META ADS & PAUSING GOOGLE ADS ===")
    meta_ok = activate_meta()
    if meta_ok:
        print("\nMeta Ads activated successfully. Now pausing Google Ads as instructed...")
        google_ok = pause_google_ads()
        if google_ok:
            print("\nALL ACTIONS COMPLETED SUCCESSFULLY!")
        else:
            sys.exit(1)
    else:
        print("\nMeta activation encountered issues. Google Ads was NOT paused.")
        sys.exit(1)
