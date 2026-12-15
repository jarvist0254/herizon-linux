import json
from pathlib import Path
from google_sdk import sdk_client, query

cid = "3166448003"
client = sdk_client()

# 1. Search for campaigns and ad groups matching PyRe
print("=== QUERYING CAMPAIGNS AND AD GROUPS ===")
ad_groups = query(client, cid, """
    SELECT 
        campaign.id, 
        campaign.name, 
        campaign.status,
        ad_group.id, 
        ad_group.name, 
        ad_group.status,
        ad_group.type,
        ad_group.cpc_bid_micros
    FROM ad_group 
    WHERE campaign.status != 'REMOVED' AND ad_group.status != 'REMOVED'
""")

pyre_groups = []
for row in ad_groups:
    ag_name = row.ad_group.name
    camp_name = row.campaign.name
    print(f"Campaign: {camp_name} ({row.campaign.id}) | AdGroup: {ag_name} ({row.ad_group.id}) | Status: {row.ad_group.status.name}")
    if "pyre" in ag_name.lower() or "pyre" in camp_name.lower():
        pyre_groups.append({
            "campaign_id": str(row.campaign.id),
            "campaign_name": camp_name,
            "campaign_status": row.campaign.status.name,
            "ad_group_id": str(row.ad_group.id),
            "ad_group_name": ag_name,
            "ad_group_status": row.ad_group.status.name,
            "cpc_bid_usd": row.ad_group.cpc_bid_micros / 1_000_000 if row.ad_group.cpc_bid_micros else 0,
        })

print("\n=== PYRE AD GROUPS FOUND ===")
print(json.dumps(pyre_groups, indent=2))

for pg in pyre_groups:
    ag_id = pg["ad_group_id"]
    print(f"\n========================================================")
    print(f"DETAILS FOR AD GROUP: {pg['ad_group_name']} ({ag_id})")
    print(f"========================================================")

    # 2. Ads in this group
    ads = query(client, cid, f"""
        SELECT 
            ad_group_ad.ad.id,
            ad_group_ad.ad.name,
            ad_group_ad.ad.type,
            ad_group_ad.ad.final_urls,
            ad_group_ad.status,
            ad_group_ad.ad.responsive_search_ad.headlines,
            ad_group_ad.ad.responsive_search_ad.descriptions,
            ad_group_ad.ad.responsive_search_ad.path1,
            ad_group_ad.ad.responsive_search_ad.path2
        FROM ad_group_ad 
        WHERE ad_group.id = {ag_id} AND ad_group_ad.status != 'REMOVED'
    """)
    print(f"\n--- ADS ({len(ads)}) ---")
    for a in ads:
        ad_obj = a.ad_group_ad.ad
        headlines = [h.text for h in ad_obj.responsive_search_ad.headlines]
        descriptions = [d.text for d in ad_obj.responsive_search_ad.descriptions]
        print(f"Ad ID: {ad_obj.id}, Status: {a.ad_group_ad.status.name}, Type: {ad_obj.type_.name}")
        print(f"Final URLs: {list(ad_obj.final_urls)}")
        print(f"Paths: /{ad_obj.responsive_search_ad.path1}/{ad_obj.responsive_search_ad.path2}")
        print(f"Headlines ({len(headlines)}): {headlines}")
        print(f"Descriptions ({len(descriptions)}): {descriptions}")

    # 3. Keywords & Criteria
    criteria = query(client, cid, f"""
        SELECT 
            ad_group_criterion.criterion_id,
            ad_group_criterion.keyword.text,
            ad_group_criterion.keyword.match_type,
            ad_group_criterion.status,
            ad_group_criterion.negative,
            ad_group_criterion.type
        FROM ad_group_criterion 
        WHERE ad_group.id = {ag_id} AND ad_group_criterion.status != 'REMOVED'
    """)
    positive_keywords = []
    negative_keywords = []
    other_criteria = []
    for c in criteria:
        crit = c.ad_group_criterion
        if crit.type_.name == "KEYWORD":
            item = {
                "id": str(crit.criterion_id),
                "text": crit.keyword.text,
                "match_type": crit.keyword.match_type.name,
                "status": crit.status.name,
            }
            if crit.negative:
                negative_keywords.append(item)
            else:
                positive_keywords.append(item)
        else:
            other_criteria.append({
                "id": str(crit.criterion_id),
                "type": crit.type_.name,
                "status": crit.status.name,
                "negative": crit.negative,
            })

    print(f"\n--- POSITIVE KEYWORDS ({len(positive_keywords)}) ---")
    for k in positive_keywords:
        print(f"  [{k['match_type']}] {k['text']} (Status: {k['status']})")

    print(f"\n--- NEGATIVE KEYWORDS ({len(negative_keywords)}) ---")
    for k in negative_keywords:
        print(f"  [NEGATIVE {k['match_type']}] {k['text']}")

    if other_criteria:
        print(f"\n--- OTHER CRITERIA ({len(other_criteria)}) ---")
        for oc in other_criteria:
            print(f"  {oc['type']} (Negative: {oc['negative']}, Status: {oc['status']})")

    # 4. Ad Group Assets (Images, Sitelinks, Callouts, etc.)
    try:
        assets = query(client, cid, f"""
            SELECT 
                ad_group.id,
                ad_group_asset.asset,
                ad_group_asset.field_type,
                ad_group_asset.status,
                asset.id,
                asset.name,
                asset.type,
                asset.image_asset.full_size.url,
                asset.text_asset.text
            FROM ad_group_asset 
            WHERE ad_group.id = {ag_id} AND ad_group_asset.status != 'REMOVED'
        """)
        print(f"\n--- AD GROUP ASSETS ({len(assets)}) ---")
        for asset_row in assets:
            aga = asset_row.ad_group_asset
            asst = asset_row.asset
            print(f"Field: {aga.field_type.name} | Asset ID: {asst.id} | Name: {asst.name} | Type: {asst.type_.name} | Status: {aga.status.name}")
            if asst.image_asset.full_size.url:
                print(f"  Image URL: {asst.image_asset.full_size.url}")
            if asst.text_asset.text:
                print(f"  Text: {asst.text_asset.text}")
    except Exception as e:
        print(f"Asset query error: {e}")

    # 5. User Interest Audience Details
    try:
        audiences = query(client, cid, f"""
            SELECT 
                ad_group_criterion.criterion_id,
                ad_group_criterion.user_interest.user_interest_category,
                ad_group_criterion.status
            FROM ad_group_criterion 
            WHERE ad_group.id = {ag_id} AND ad_group_criterion.type = 'USER_INTEREST'
        """)
        print(f"\n--- USER INTEREST / AUDIENCE CRITERIA ({len(audiences)}) ---")
        for aud in audiences:
            print(f"  Criterion ID: {aud.ad_group_criterion.criterion_id} | Category: {aud.ad_group_criterion.user_interest.user_interest_category} | Status: {aud.ad_group_criterion.status.name}")
    except Exception as e:
        print(f"Audience query error: {e}")
