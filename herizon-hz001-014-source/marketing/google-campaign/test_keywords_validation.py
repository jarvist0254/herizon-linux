from google_sdk import sdk_client
from google.ads.googleads.errors import GoogleAdsException

cid = "3166448003"
client = sdk_client()
ad_group_id = "201618683964"
ad_group_resource = f"customers/{cid}/adGroups/{ad_group_id}"

print("=== TESTING VALIDATE_ONLY: Adding Heavy Python / CPU & GPU Keywords ===")
new_keywords = [
    "python gpu acceleration windows",
    "python cuda local execution",
    "run python on gpu local",
    "python gpu compute manager",
    "python heavy workload execution",
    "python multiprocessing cpu gpu",
    "python vram memory manager",
    "local python script runner gpu",
    "python parallel execution local",
    "cuda python workload runner",
]

ops = []
for term in new_keywords:
    for match in ["EXACT", "PHRASE"]:
        op = client.get_type("MutateOperation")
        crit_op = op.ad_group_criterion_operation.create
        crit_op.ad_group = ad_group_resource
        crit_op.status = client.enums.AdGroupCriterionStatusEnum.PAUSED
        crit_op.keyword.text = term
        crit_op.keyword.match_type = getattr(client.enums.KeywordMatchTypeEnum, match)
        ops.append(op)

req = client.get_type("MutateGoogleAdsRequest")
req.customer_id = cid
req.mutate_operations.extend(ops)
req.partial_failure = False
req.validate_only = True  # VALIDATE ONLY - ZERO MUTATIONS

service = client.get_service("GoogleAdsService")
try:
    service.mutate(request=req)
    print(f"SUCCESS: Google Ads API validated all {len(ops)} new heavy Python/GPU keywords in validate_only mode!")
except GoogleAdsException as exc:
    print(f"FAILED: Google Ads API rejected with:")
    for err in exc.failure.errors:
        print(f"  Error: {err.error_code} - {err.message}")
except Exception as e:
    print(f"Error: {e}")
