"""Enable the already-created $1 Line and $2.28 Store campaigns. No other spend."""
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from google.protobuf import field_mask_pb2
from google_sdk import sdk_client

CID = "3166448003"
LINE = "24227564609"
STORE = "24271230870"


def mask(*paths):
    return field_mask_pb2.FieldMask(paths=list(paths))


def main():
    client = sdk_client()
    svc = client.get_service("GoogleAdsService")

    def rows(sql):
        return list(svc.search(customer_id=CID, query=sql))

    budgets = {str(r.campaign.id): r.campaign_budget.amount_micros for r in rows(
        "SELECT campaign.id, campaign.status, campaign_budget.amount_micros FROM campaign WHERE campaign.status != 'REMOVED'")}
    if budgets.get(LINE) != 1_000_000 or budgets.get(STORE) != 2_280_000:
        raise SystemExit(f"budget guard failed: {budgets}")
    enabled = [r for r in rows("SELECT campaign.id FROM campaign WHERE campaign.status = 'ENABLED'")]
    if enabled:
        raise SystemExit("a campaign is already enabled")

    ops = []

    def add(kind):
        op = client.get_type("MutateOperation")
        ops.append(op)
        return getattr(op, kind + "_operation")

    groups = rows(f"SELECT ad_group.resource_name, ad_group.name FROM ad_group WHERE campaign.id = {LINE}")
    for row in groups:
        gop = add("ad_group")
        gop.update.resource_name = row.ad_group.resource_name
        gop.update.status = (client.enums.AdGroupStatusEnum.ENABLED
                             if row.ad_group.name.startswith("Line by JE Horizon")
                             else client.enums.AdGroupStatusEnum.PAUSED)
        client.copy_from(gop.update_mask, mask("status"))

    ads = rows(f"""
        SELECT ad_group_ad.resource_name, ad_group_ad.status, ad_group.name, ad_group_ad.ad.final_urls
        FROM ad_group_ad WHERE campaign.id = {LINE}
    """)
    for row in ads:
        if row.ad_group_ad.status.name == "REMOVED":
            continue
        if not row.ad_group.name.startswith("Line by JE Horizon"):
            continue
        if "https://line.jehorizon.com/" not in list(row.ad_group_ad.ad.final_urls):
            raise SystemExit("Line ad is not pointed at line.jehorizon.com")
        aop = add("ad_group_ad")
        aop.update.resource_name = row.ad_group_ad.resource_name
        aop.update.status = client.enums.AdGroupAdStatusEnum.ENABLED
        client.copy_from(aop.update_mask, mask("status"))

    for cid_ in (LINE, STORE):
        cop = add("campaign")
        cop.update.resource_name = f"customers/{CID}/campaigns/{cid_}"
        cop.update.status = client.enums.CampaignStatusEnum.ENABLED
        client.copy_from(cop.update_mask, mask("status"))

    req = client.get_type("MutateGoogleAdsRequest")
    req.customer_id = CID
    req.mutate_operations.extend(ops)
    req.partial_failure = False
    svc.mutate(request=req)

    final = rows("""
        SELECT campaign.id, campaign.name, campaign.status, campaign.end_date_time, campaign_budget.amount_micros
        FROM campaign WHERE campaign.status = 'ENABLED'
    """)
    total = sum(r.campaign_budget.amount_micros for r in final)
    countries = rows(f"""
        SELECT campaign_criterion.location.geo_target_constant
        FROM campaign_criterion
        WHERE campaign.id = {STORE} AND campaign_criterion.type = 'LOCATION'
    """)
    line_geo = rows(f"""
        SELECT campaign_criterion.location.geo_target_constant
        FROM campaign_criterion
        WHERE campaign.id = {LINE} AND campaign_criterion.type = 'LOCATION' AND campaign_criterion.negative = FALSE
    """)
    out = {
        "enabled_daily_usd": total / 1_000_000,
        "thirty_day_cap_usd": round(total / 1_000_000 * 30.4, 2),
        "store_countries": len(countries),
        "line_locations": [r.campaign_criterion.location.geo_target_constant for r in line_geo],
        "campaigns": [{"id": str(r.campaign.id), "name": r.campaign.name, "daily_usd": r.campaign_budget.amount_micros / 1_000_000,
                       "end": r.campaign.end_date_time} for r in final],
    }
    print(json.dumps(out, indent=2))
    if total != 3_280_000:
        raise SystemExit("enabled total is not $3.28")


if __name__ == "__main__":
    main()
