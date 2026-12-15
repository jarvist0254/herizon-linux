"""Enable a $3.28/day search rollout. $100 over 30 days. Nothing else.

Line stays on the existing paused campaign, United States only, $1.00/day,
landing https://line.jehorizon.com/
FilePerch, OmniHorizon, PyRe, and Wittlet get a new Search campaign,
$2.28/day, every country Google will target, Microsoft Store final URLs.

The old $10/day budget is lowered before either campaign is enabled.
The HVAC experiment is left paused. If the enabled daily total is not
exactly $3.28, both new deliveries are paused again.
"""
import json
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from google.protobuf import field_mask_pb2
from google_sdk import sdk_client

def mask(*paths):
    return field_mask_pb2.FieldMask(paths=list(paths))

CID = "3166448003"
LINE_CAMPAIGN = "24227564609"
LINE_DAILY = 1_000_000
STORE_DAILY = 2_280_000
END = (datetime.now(timezone.utc).date() + timedelta(days=30)).isoformat()
STORE = {
    "FilePerch": "https://apps.microsoft.com/detail/9NQXV7HD0MMX",
    "OmniHorizon": "https://apps.microsoft.com/detail/9NJSG0QJ7WCF",
    "PyRe GPU": "https://apps.microsoft.com/detail/9MZPG0LSZS31",
    "Wittlet": "https://apps.microsoft.com/detail/9PD8F625136L",
}
LINE_URL = "https://line.jehorizon.com/"


def search(client, sql):
    svc = client.get_service("GoogleAdsService")
    return list(svc.search(customer_id=CID, query=sql))


def countries(client):
    rows = search(client, """
        SELECT geo_target_constant.id, geo_target_constant.country_code
        FROM geo_target_constant
        WHERE geo_target_constant.target_type = 'Country'
          AND geo_target_constant.status = 'ENABLED'
    """)
    ids = []
    for row in rows:
        code = row.geo_target_constant.country_code
        if code and len(code) == 2:
            ids.append(str(row.geo_target_constant.id))
    if len(ids) < 200:
        raise SystemExit(f"only {len(ids)} countries returned")
    return ids


def rsa(client, ad, url, path1, headlines, descriptions):
    ad.ad.final_urls.append(url)
    rsa = ad.ad.responsive_search_ad
    rsa.path1 = path1
    rsa.path2 = "free"
    for text in headlines:
        asset = client.get_type("AdTextAsset")
        asset.text = text
        rsa.headlines.append(asset)
    for text in descriptions:
        asset = client.get_type("AdTextAsset")
        asset.text = text
        rsa.descriptions.append(asset)


def main():
    client = sdk_client()
    svc = client.get_service("GoogleAdsService")
    groups = search(client, f"""
        SELECT ad_group.id, ad_group.name, ad_group.resource_name, campaign.id
        FROM ad_group WHERE campaign.id = {LINE_CAMPAIGN}
    """)
    names = {row.ad_group.name: row.ad_group.resource_name for row in groups}
    print("line groups", sorted(names))
    budget = search(client, f"""
        SELECT campaign_budget.resource_name, campaign_budget.amount_micros
        FROM campaign WHERE campaign.id = {LINE_CAMPAIGN}
    """)[0].campaign_budget
    print("line budget before", budget.amount_micros, budget.resource_name)
    if budget.amount_micros != 10_000_000:
        raise SystemExit("refusing: Line campaign budget is not the known paused $10")

    ops = []

    def add(kind):
        op = client.get_type("MutateOperation")
        ops.append(op)
        return getattr(op, kind + "_operation")

    bop = add("campaign_budget")
    bop.update.resource_name = budget.resource_name
    bop.update.amount_micros = LINE_DAILY
    client.copy_from(bop.update_mask, mask("amount_micros"))

    cop = add("campaign")
    cop.update.resource_name = f"customers/{CID}/campaigns/{LINE_CAMPAIGN}"
    cop.update.end_date_time = END + " 23:59:59"
    client.copy_from(cop.update_mask, mask("end_date_time"))

    for name, resource in names.items():
        if name.startswith("Line by JE Horizon"):
            continue
        gop = add("ad_group")
        gop.update.resource_name = resource
        gop.update.status = client.enums.AdGroupStatusEnum.PAUSED
        client.copy_from(gop.update_mask, mask("status"))

    # New global store campaign. Created paused, then enabled only after readback.
    budget_r = f"customers/{CID}/campaignBudgets/-1"
    campaign_r = f"customers/{CID}/campaigns/-2"
    b = add("campaign_budget").create
    b.resource_name = budget_r
    b.name = f"JE Horizon store global | USD2.28 | through {END}"
    b.amount_micros = STORE_DAILY
    b.explicitly_shared = False
    b.delivery_method = client.enums.BudgetDeliveryMethodEnum.STANDARD
    c = add("campaign").create
    c.resource_name = campaign_r
    c.name = f"JE Horizon | Store global | through {END}"
    c.status = client.enums.CampaignStatusEnum.PAUSED
    c.advertising_channel_type = client.enums.AdvertisingChannelTypeEnum.SEARCH
    c.campaign_budget = budget_r
    c.manual_cpc = client.get_type("ManualCpc")
    c.contains_eu_political_advertising = client.enums.EuPoliticalAdvertisingStatusEnum.DOES_NOT_CONTAIN_EU_POLITICAL_ADVERTISING
    c.network_settings.target_google_search = True
    c.network_settings.target_search_network = False
    c.network_settings.target_content_network = False
    c.network_settings.target_partner_search_network = False
    c.geo_target_type_setting.positive_geo_target_type = client.enums.PositiveGeoTargetTypeEnum.PRESENCE
    c.end_date_time = END + " 23:59:59"
    c.final_url_suffix = "utm_source=google&utm_medium=cpc&utm_campaign=store_slow_roll"

    geo_ids = countries(client)
    print("countries", len(geo_ids))
    for geo_id in geo_ids:
        crit = add("campaign_criterion").create
        crit.campaign = campaign_r
        crit.location.geo_target_constant = f"geoTargetConstants/{geo_id}"

    groups_spec = [
        ("FilePerch", "fileperch", STORE["FilePerch"],
         ["Find the file on your PC", "Free Microsoft Store app", "First month is free", "Your files stay here", "Same search, same file", "No cloud upload"],
         ["The file is already on this PC. FilePerch finds it. Free download, first month free.", "Search a name or what the document was about. The index never leaves the machine."],
         ["local file search windows", "find files on my pc", "fileperch"]),
        ("OmniHorizon", "omni", STORE["OmniHorizon"],
         ["The shop, on one PC", "Free Microsoft Store app", "First month is free", "Inventory and invoices", "Scan a barcode", "No per-seat fee"],
         ["Stock, quotes, invoices, and the job file, on your own PC. Free download.", "Thirty days with everything on. Then $9.99 a month if you keep it. No seat fee."],
         ["offline crm windows", "inventory invoicing software", "omnihorizon"]),
        ("PyRe GPU", "pyre", STORE["PyRe GPU"],
         ["Run it on your GPU", "Free Microsoft Store app", "First month is free", "CUDA, ROCm, or Arc", "Local Python jobs", "No token meter"],
         ["Point a Python job at the GPU in the box. Free download, first month free.", "Pinned CUDA, ROCm, Arc, or CPU environments. The run stays on the machine."],
         ["local python gpu", "cuda python windows", "pyre gpu"]),
        ("Wittlet", "wittlet", STORE["Wittlet"],
         ["A desktop companion", "Free Microsoft Store app", "First month is free", "Answers stay on the PC", "Works on a normal PC", "Offline writing help"],
         ["A small desktop companion for writing and questions. Free download.", "The first month is free. It runs on the PC, including machines that are not workstations."],
         ["offline ai assistant", "local desktop assistant", "wittlet"]),
    ]
    for index, (name, path1, url, headlines, descriptions, keywords) in enumerate(groups_spec):
        for text in headlines:
            if len(text) > 30:
                raise SystemExit(f"headline too long: {text}")
        for text in descriptions:
            if len(text) > 90:
                raise SystemExit(f"description too long: {text}")
        group_r = f"customers/{CID}/adGroups/{-10 - index}"
        g = add("ad_group").create
        g.resource_name = group_r
        g.name = name + " | Store"
        g.campaign = campaign_r
        g.status = client.enums.AdGroupStatusEnum.ENABLED
        g.type_ = client.enums.AdGroupTypeEnum.SEARCH_STANDARD
        g.cpc_bid_micros = 400_000
        ad = add("ad_group_ad").create
        ad.ad_group = group_r
        ad.status = client.enums.AdGroupAdStatusEnum.ENABLED
        rsa(client, ad, url, path1, headlines, descriptions)
        for term in keywords:
            k = add("ad_group_criterion").create
            k.ad_group = group_r
            k.status = client.enums.AdGroupCriterionStatusEnum.ENABLED
            k.keyword.text = term
            k.keyword.match_type = client.enums.KeywordMatchTypeEnum.PHRASE

    request = client.get_type("MutateGoogleAdsRequest")
    request.customer_id = CID
    request.mutate_operations.extend(ops)
    request.partial_failure = False
    request.validate_only = True
    svc.mutate(request=request)
    print("VALIDATE_OK", "ops", len(ops), "end", END)
    request.validate_only = False
    svc.mutate(request=request)
    print("CREATED_PAUSED_STORE_AND_LOWERED_LINE_BUDGET")

    # Read back before any enable.
    rows = search(client, """
        SELECT campaign.id, campaign.name, campaign.status, campaign_budget.amount_micros
        FROM campaign WHERE campaign.status != 'REMOVED'
    """)
    enabled_daily = 0
    for row in rows:
        print("now", row.campaign.id, row.campaign.status.name, row.campaign_budget.amount_micros, row.campaign.name)
        if row.campaign.status.name == "ENABLED":
            enabled_daily += row.campaign_budget.amount_micros
    line = [r for r in rows if str(r.campaign.id) == LINE_CAMPAIGN][0]
    if line.campaign_budget.amount_micros != LINE_DAILY or line.campaign.status.name != "PAUSED":
        raise SystemExit("Line budget was not lowered while paused")
    store = [r for r in rows if "Store global" in r.campaign.name]
    if len(store) != 1 or store[0].campaign_budget.amount_micros != STORE_DAILY:
        raise SystemExit("store campaign budget mismatch")
    if enabled_daily != 0:
        raise SystemExit(f"something is already spending: {enabled_daily}")

    # Enable Line campaign, its Lead Rescue group, and the store campaign.
    enable = []
    def en(kind):
        op = client.get_type("MutateOperation")
        enable.append(op)
        return getattr(op, kind + "_operation")
    for row in groups:
        if not row.ad_group.name.startswith("Line by JE Horizon"):
            continue
        gop = en("ad_group")
        gop.update.resource_name = row.ad_group.resource_name
        gop.update.status = client.enums.AdGroupStatusEnum.ENABLED
        client.copy_from(gop.update_mask, mask("status"))
    lead_ads = search(client, f"""
        SELECT ad_group_ad.resource_name, ad_group_ad.ad.resource_name, ad_group.name
        FROM ad_group_ad WHERE campaign.id = {LINE_CAMPAIGN}
    """)
    for row in lead_ads:
        if not row.ad_group.name.startswith("Line by JE Horizon"):
            continue
        aop = en("ad_group_ad")
        aop.update.resource_name = row.ad_group_ad.resource_name
        aop.update.status = client.enums.AdGroupAdStatusEnum.ENABLED
        client.copy_from(aop.update_mask, mask("status"))
        dop = en("ad")
        dop.update.resource_name = row.ad_group_ad.ad.resource_name
        dop.update.final_urls.append(LINE_URL)
        client.copy_from(dop.update_mask, mask("final_urls"))
    cop = en("campaign")
    cop.update.resource_name = f"customers/{CID}/campaigns/{LINE_CAMPAIGN}"
    cop.update.status = client.enums.CampaignStatusEnum.ENABLED
    client.copy_from(cop.update_mask, mask("status"))
    sop = en("campaign")
    sop.update.resource_name = store[0].campaign.resource_name
    sop.update.status = client.enums.CampaignStatusEnum.ENABLED
    client.copy_from(sop.update_mask, mask("status"))
    req2 = client.get_type("MutateGoogleAdsRequest")
    req2.customer_id = CID
    req2.mutate_operations.extend(enable)
    req2.partial_failure = False
    svc.mutate(request=req2)

    final = search(client, """
        SELECT campaign.id, campaign.name, campaign.status, campaign.end_date_time,
               campaign_budget.amount_micros
        FROM campaign WHERE campaign.status = 'ENABLED'
    """)
    total = 0
    out = []
    for row in final:
        total += row.campaign_budget.amount_micros
        out.append({"id": str(row.campaign.id), "name": row.campaign.name, "status": row.campaign.status.name,
                    "daily_usd": row.campaign_budget.amount_micros / 1_000_000, "end": row.campaign.end_date_time})
    print(json.dumps({"enabled_daily_usd": total / 1_000_000, "cap_30_day_usd": round(total / 1_000_000 * 30.4, 2), "campaigns": out}, indent=2))
    if total != LINE_DAILY + STORE_DAILY:
        # Roll back. Do not leave an unexpected budget live.
        rollback = []
        for row in final:
            op = client.get_type("MutateOperation")
            rollback.append(op)
            op.campaign_operation.update.resource_name = row.campaign.resource_name
            op.campaign_operation.update.status = client.enums.CampaignStatusEnum.PAUSED
            client.copy_from(op.campaign_operation.update_mask, mask("status"))
        req3 = client.get_type("MutateGoogleAdsRequest")
        req3.customer_id = CID
        req3.mutate_operations.extend(rollback)
        svc.mutate(request=req3)
        raise SystemExit("rolled back: enabled daily total was not $3.28")


if __name__ == "__main__":
    main()
