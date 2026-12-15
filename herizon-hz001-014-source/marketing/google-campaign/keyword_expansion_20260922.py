"""Expand the two live Search campaigns to 210 specific phrase-match terms.

This script changes only enabled ad-group maximum CPCs and positive keywords.
It does not change budgets, campaign status, locations, dates, ads, or negatives.
"""
import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from google.protobuf import field_mask_pb2
from google_sdk import sdk_client

CID = "3166448003"
LINE = "24276706955"
STORE = "24271230870"
MAX_CPC_MICROS = 500_000

LINE_CURRENT = (
    "ai receptionist for contractors", "contractor answering service ai",
    "contractor crm software", "electrical contractor software",
    "handyman scheduling software", "hvac receptionist software",
    "missed call text back contractor", "plumbing business crm",
    "service business dispatch software",
)
LINE_CORE = (
    "after hours answering service contractor", "after hours call answering contractor",
    "contractor missed call follow up", "service business missed call text back",
    "text back missed calls business", "contractor lead follow up software",
    "service contractor lead follow up", "contractor lead response software",
    "contractor customer follow up software", "contractor appointment scheduling software",
    "service business scheduling software", "field service scheduling software",
    "small contractor dispatch software", "trade contractor dispatch software",
    "service business call management", "contractor call management software",
    "contractor phone answering software", "contractor intake software",
    "service business intake software", "contractor job intake software",
    "after hours call handling contractor", "contractor office phone answering",
    "contractor virtual receptionist software", "contractor customer intake software",
    "service call booking software", "contractor appointment booking software",
    "home service lead response software", "home service call management",
    "field service lead follow up", "field service appointment scheduling",
    "field service phone answering",
)
LINE_TRADES = (
    "plumbing", "hvac", "electrical", "roofing", "handyman", "landscaping",
    "pest control", "garage door", "appliance repair", "auto repair",
)
LINE_VERTICALS = tuple(
    f"{trade} {workflow}"
    for trade in LINE_TRADES
    for workflow in (
        "answering service software", "missed call text back", "lead follow up software",
        "appointment scheduling software", "dispatch software",
    )
)

TARGETS = {
    "Line by JE Horizon | US": LINE_CURRENT + LINE_CORE + LINE_VERTICALS,
    "FilePerch | Store": (
        "fileperch", "find files on my pc", "local file search windows",
        "find text in files windows", "search text inside files windows",
        "search inside documents windows", "find pdf by content windows",
        "search pdf text windows", "windows document content search",
        "local document search software", "desktop document search windows",
        "find document by phrase", "find file by contents windows",
        "search files by keyword windows", "find files by description",
        "semantic document search windows", "offline file search windows",
        "private file search software", "search file contents offline",
        "windows file index search", "search files without cloud",
        "search office documents windows", "file content search tool",
        "local search index windows", "find a document on my pc",
        "document search app windows", "search folders by content",
        "find files by text inside", "windows file search app",
        "search scanned pdf text windows",
    ),
    "OmniHorizon | Store": (
        "inventory invoicing software", "offline crm windows", "omnihorizon",
        "inventory invoice software windows", "offline inventory software windows",
        "desktop inventory invoice software", "small business quote invoice software",
        "desktop quote invoice software", "barcode inventory software windows",
        "local inventory management software", "inventory and invoicing desktop app",
        "invoice and stock management software", "small business stock control software",
        "desktop inventory system small business", "offline invoicing software windows",
        "desktop invoice software small business", "estimate invoice software desktop",
        "quote to invoice software windows", "job quote invoice software",
        "local customer quote software", "inventory billing software windows",
        "windows stock management software", "purchase order invoice software desktop",
        "small business job management software", "desktop business management software",
        "local invoicing app windows", "offline business management software",
        "barcode stock control software", "inventory quotation software",
        "small business inventory desktop",
    ),
    "PyRe GPU | Store": (
        "cuda python windows", "pyre gpu", "python gpu",
        "run python script on gpu windows", "python gpu task runner",
        "python script gpu scheduler", "python virtual environment gpu",
        "cuda environment manager windows", "python cuda environment windows",
        "local python execution tool", "python workload runner", "python batch runner windows",
        "python gpu executor", "manage python environments windows",
        "reproducible python runs", "run python locally gpu", "gpu python job queue",
        "windows gpu python runner", "python script using gpu", "run python script cuda",
        "gpu accelerated python windows", "local ai python runner",
        "python task execution software", "python job record software",
        "python run logging tool", "python environment isolation windows",
        "offline python runner windows", "python compute job runner",
        "local gpu job manager", "python workload scheduler desktop",
    ),
    "Wittlet | Store": (
        "local desktop assistant", "offline ai assistant", "wittlet",
        "offline desktop assistant windows", "private writing assistant windows",
        "local writing assistant pc", "offline ai companion windows",
        "desktop ai assistant no cloud", "offline text assistant windows",
        "local document assistant windows", "private desktop ai assistant",
        "ai writing tool offline", "local ai writer windows", "offline chatbot windows",
        "desktop chatbot offline", "personal ai assistant windows",
        "private ai assistant windows", "no cloud writing assistant",
        "on device writing assistant", "windows offline assistant",
        "local llm desktop assistant", "offline text generator windows",
        "personal writing companion windows", "desktop writing companion",
        "local ai companion pc", "offline creative writing app",
        "private chatbot windows", "ai assistant for normal pc",
        "offline question answering windows", "private writing app windows",
    ),
}
TOTAL_TARGET_KEYWORDS = 210
SHORT_LEGACY_TERMS = {"fileperch", "omnihorizon", "pyre gpu", "python gpu", "wittlet"}


def mask(*paths):
    return field_mask_pb2.FieldMask(paths=list(paths))


def validation_request(client, request_type, operations):
    request = client.get_type(request_type)
    request.customer_id = CID
    request.operations.extend(operations)
    request.partial_failure = False
    request.validate_only = True
    return request


def validate_targets():
    expected = {
        "Line by JE Horizon | US": 90,
        "FilePerch | Store": 30,
        "OmniHorizon | Store": 30,
        "PyRe GPU | Store": 30,
        "Wittlet | Store": 30,
    }
    if {name: len(terms) for name, terms in TARGETS.items()} != expected:
        raise SystemExit("keyword target counts are not the approved 90/30/30/30/30")
    if sum(len(terms) for terms in TARGETS.values()) != TOTAL_TARGET_KEYWORDS:
        raise SystemExit("keyword target total is not 210")
    for name, terms in TARGETS.items():
        if len({term.casefold() for term in terms}) != len(terms):
            raise SystemExit(f"duplicate keyword in {name}")
        short = {term for term in terms if len(term.split()) < 3}
        if not short.issubset(SHORT_LEGACY_TERMS):
            raise SystemExit(f"new short keyword in {name}: {sorted(short - SHORT_LEGACY_TERMS)}")


def current_groups(service):
    rows = service.search(customer_id=CID, query=f"""
        SELECT campaign.id, ad_group.resource_name, ad_group.name, ad_group.cpc_bid_micros,
               ad_group_criterion.keyword.text
        FROM keyword_view
        WHERE campaign.id IN ({LINE}, {STORE})
          AND ad_group_criterion.status = 'ENABLED'
    """)
    groups = {}
    for row in rows:
        name = row.ad_group.name
        if name not in TARGETS:
            continue
        group = groups.setdefault(name, {
            "resource_name": row.ad_group.resource_name,
            "cpc_bid_micros": row.ad_group.cpc_bid_micros,
            "keywords": set(),
        })
        group["keywords"].add(row.ad_group_criterion.keyword.text.casefold())
    if set(groups) != set(TARGETS):
        raise SystemExit(f"expected five target groups, found {sorted(groups)}")
    return groups


def verify(service):
    groups = current_groups(service)
    for name, target in TARGETS.items():
        group = groups[name]
        if group["cpc_bid_micros"] != MAX_CPC_MICROS:
            raise SystemExit(f"{name} bid is {group['cpc_bid_micros']}, not {MAX_CPC_MICROS}")
        if group["keywords"] != {term.casefold() for term in target}:
            raise SystemExit(f"{name} keyword readback does not match the approved target")
    campaigns = list(service.search(customer_id=CID, query=f"""
        SELECT campaign.id, campaign.status, campaign.end_date_time, campaign_budget.amount_micros
        FROM campaign WHERE campaign.id IN ({LINE}, {STORE})
    """))
    expected_campaigns = {
        LINE: ("ENABLED", "2026-10-22 23:59:59", 1_000_000),
        STORE: ("ENABLED", "2026-10-22 23:59:59", 2_280_000),
    }
    actual = {str(row.campaign.id): (row.campaign.status.name, row.campaign.end_date_time,
                                      row.campaign_budget.amount_micros) for row in campaigns}
    if actual != expected_campaigns:
        raise SystemExit(f"campaign guard failed: {actual}")
    print("VERIFY_OK", TOTAL_TARGET_KEYWORDS, "keywords at USD0.50 max CPC; daily total USD3.28")


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--verify", action="store_true")
    args = parser.parse_args()
    validate_targets()
    client = sdk_client()
    service = client.get_service("GoogleAdsService")
    if args.verify:
        verify(service)
        return
    groups = current_groups(service)
    additions = {
        name: [term for term in target if term.casefold() not in groups[name]["keywords"]]
        for name, target in TARGETS.items()
    }
    print("planned keywords", sum(len(v) for v in additions.values()),
          "planned bid updates", sum(g["cpc_bid_micros"] != MAX_CPC_MICROS for g in groups.values()))
    if args.dry_run:
        return
    bid_ops = []
    keyword_ops = []
    for name, group in groups.items():
        if group["cpc_bid_micros"] != MAX_CPC_MICROS:
            op = client.get_type("AdGroupOperation")
            op.update.resource_name = group["resource_name"]
            op.update.cpc_bid_micros = MAX_CPC_MICROS
            client.copy_from(op.update_mask, mask("cpc_bid_micros"))
            bid_ops.append(op)
        for term in additions[name]:
            op = client.get_type("AdGroupCriterionOperation")
            criterion = op.create
            criterion.ad_group = group["resource_name"]
            criterion.status = client.enums.AdGroupCriterionStatusEnum.ENABLED
            criterion.keyword.text = term
            criterion.keyword.match_type = client.enums.KeywordMatchTypeEnum.PHRASE
            keyword_ops.append(op)
    if len(keyword_ops) != 189 or len(bid_ops) != 5:
        raise SystemExit(f"refusing unexpected mutation: {len(keyword_ops)} keywords, {len(bid_ops)} bids")
    client.get_service("AdGroupService").mutate_ad_groups(
        request=validation_request(client, "MutateAdGroupsRequest", bid_ops))
    client.get_service("AdGroupCriterionService").mutate_ad_group_criteria(
        request=validation_request(client, "MutateAdGroupCriteriaRequest", keyword_ops))
    client.get_service("AdGroupService").mutate_ad_groups(customer_id=CID, operations=bid_ops)
    client.get_service("AdGroupCriterionService").mutate_ad_group_criteria(customer_id=CID, operations=keyword_ops)
    verify(service)


if __name__ == "__main__":
    main()
