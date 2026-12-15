"""Add headlines, descriptions, and negative keywords. Does not change budgets."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from google.protobuf import field_mask_pb2
from google_sdk import sdk_client

CID = "3166448003"
LINE = "24276706955"
STORE = "24271230870"

EXTRA = {
    "FilePerch": {
        "headlines": [
            "Search this PC, not the cloud",
            "Open the real file",
            "Hash the bytes first",
            "Name, path, or topic",
            "Duplicates without deleting",
            "Works if Everything is off",
            "No file leaves the machine",
            "Free download",
            "Thirty days, full search",
        ],
        "descriptions": [
            "Type a name fragment or what the document was about. The same query returns the same file.",
            "It will not open an exe from a hit, or follow a shortcut into a credential store.",
        ],
    },
    "OmniHorizon": {
        "headlines": [
            "Quotes on your own PC",
            "The job file stays here",
            "Stock that is running out",
            "Phone camera barcode",
            "One flat monthly price",
            "Not a seat rental",
            "Search your own files",
            "Free download",
            "Thirty days, everything on",
        ],
        "descriptions": [
            "Parts, the quote, the invoice, and the file that proves the job. All of it on one PC.",
            "The assistant answers from your database and your files, not from a rented inbox.",
        ],
    },
    "PyRe": {
        "headlines": [
            "The job stays on the box",
            "Pinned per-device env",
            "CPU fallback if no GPU",
            "A receipt for every run",
            "NVIDIA, AMD, or Intel",
            "No per-token cloud bill",
            "Free download",
            "Thirty days, full catalog",
            "Then $3.99 a month",
        ],
        "descriptions": [
            "Point a job at the GPU in the box. The next job does not inherit the last job's wheels.",
            "Each run gets its own folder and a receipt: what ran, which stack, which device.",
        ],
    },
    "Wittlet": {
        "headlines": [
            "Ten characters, your color",
            "Ask it to write",
            "Look at a file you have",
            "Close the lid, still yours",
            "Not a workstation tax",
            "Free download",
            "First month is free",
            "Then $0.99 a month",
            "Or $12 for the year",
        ],
        "descriptions": [
            "A small companion on the desktop. The question is not sent away to be billed per token.",
            "Ten characters and your color. It runs on a normal PC, not only a workstation.",
        ],
    },
}

SHARED_NEG = [
    "jobs", "hiring", "salary", "career", "resume", "internship", "glassdoor", "indeed",
    "login", "sign in", "support phone", "phone number", "crack", "keygen", "torrent",
    "free download serial", "reddit", "wikipedia", "definition", "what is", "course",
    "tutorial class", "certification", "university", "textbook",
]
STORE_NEG = SHARED_NEG + [
    "contractor crm", "missed call", "hvac receptionist", "plumbing crm", "answering service",
    "qovaryx", "lead rescue", "line je horizon",
]
LINE_NEG = SHARED_NEG + [
    "gpu", "cuda", "python install", "file search", "find my files", "desktop pet", "avatar",
    "character", "microsoft store", "wittlet", "fileperch", "pyre", "omnihorizon", "qovaryx",
]


def mask(*paths):
    return field_mask_pb2.FieldMask(paths=list(paths))


def texts(assets):
    return [a.text for a in assets]


def main():
    for group, pack in EXTRA.items():
        for h in pack["headlines"]:
            if len(h) > 30:
                raise SystemExit(f"headline {group}: {h} ({len(h)})")
        for d in pack["descriptions"]:
            if len(d) > 90:
                raise SystemExit(f"description {group}: {len(d)} {d}")

    client = sdk_client()
    svc = client.get_service("GoogleAdsService")
    rows = list(svc.search(customer_id=CID, query=f"""
        SELECT ad_group.name, ad_group_ad.ad.resource_name,
               ad_group_ad.ad.responsive_search_ad.headlines,
               ad_group_ad.ad.responsive_search_ad.descriptions,
               ad_group_ad.ad.final_urls
        FROM ad_group_ad
        WHERE campaign.id = {STORE} AND ad_group_ad.status != 'REMOVED'
    """))
    ops = []
    for row in rows:
        name = row.ad_group.name
        key = next((k for k in EXTRA if name.startswith(k)), None)
        if not key:
            print("skip", name)
            continue
        pack = EXTRA[key]
        have_h = texts(row.ad_group_ad.ad.responsive_search_ad.headlines)
        have_d = texts(row.ad_group_ad.ad.responsive_search_ad.descriptions)
        headlines = have_h + [h for h in pack["headlines"] if h not in have_h]
        descriptions = have_d + [d for d in pack["descriptions"] if d not in have_d]
        headlines = headlines[:15]
        descriptions = descriptions[:4]
        print(name, "headlines", len(have_h), "->", len(headlines), "desc", len(have_d), "->", len(descriptions), list(row.ad_group_ad.ad.final_urls))
        op = client.get_type("AdOperation")
        ad = op.update
        ad.resource_name = row.ad_group_ad.ad.resource_name
        for text in headlines:
            asset = client.get_type("AdTextAsset")
            asset.text = text
            ad.responsive_search_ad.headlines.append(asset)
        for text in descriptions:
            asset = client.get_type("AdTextAsset")
            asset.text = text
            ad.responsive_search_ad.descriptions.append(asset)
        client.copy_from(op.update_mask, mask(
            "responsive_search_ad.headlines",
            "responsive_search_ad.descriptions",
        ))
        ops.append(op)
    if len(ops) != 4:
        raise SystemExit(f"expected 4 store ads, found {len(ops)}")
    client.get_service("AdService").mutate_ads(customer_id=CID, operations=ops)
    print("ADS_UPDATED")

    existing = set()
    for row in svc.search(customer_id=CID, query=f"""
        SELECT campaign.id, campaign_criterion.keyword.text
        FROM campaign_criterion
        WHERE campaign.id IN ({LINE}, {STORE})
          AND campaign_criterion.negative = TRUE
          AND campaign_criterion.type = KEYWORD
    """):
        existing.add((str(row.campaign.id), row.campaign_criterion.keyword.text.lower()))

    crits = []
    for cid, terms in ((STORE, STORE_NEG), (LINE, LINE_NEG)):
        for term in terms:
            if (cid, term.lower()) in existing:
                continue
            op = client.get_type("CampaignCriterionOperation")
            c = op.create
            c.campaign = f"customers/{CID}/campaigns/{cid}"
            c.negative = True
            c.keyword.text = term
            c.keyword.match_type = client.enums.KeywordMatchTypeEnum.PHRASE
            crits.append(op)
    print("new negatives", len(crits))
    if crits:
        client.get_service("CampaignCriterionService").mutate_campaign_criteria(customer_id=CID, operations=crits)
    print("NEGATIVES_ADDED")

    for row in svc.search(customer_id=CID, query=f"""
        SELECT campaign.id, campaign.name, campaign.status, campaign.end_date_time, campaign_budget.amount_micros
        FROM campaign WHERE campaign.id IN ({LINE}, {STORE}, 24266138524)
    """):
        print("CHECK", row.campaign.status.name, row.campaign.end_date_time, row.campaign_budget.amount_micros, row.campaign.name)
    for row in svc.search(customer_id=CID, query=f"""
        SELECT ad_group.name,
               ad_group_ad.ad.responsive_search_ad.headlines,
               ad_group_ad.ad.responsive_search_ad.descriptions
        FROM ad_group_ad WHERE campaign.id = {STORE} AND ad_group_ad.status != 'REMOVED'
    """):
        print("COUNT", row.ad_group.name, len(row.ad_group_ad.ad.responsive_search_ad.headlines), len(row.ad_group_ad.ad.responsive_search_ad.descriptions))


if __name__ == "__main__":
    main()
