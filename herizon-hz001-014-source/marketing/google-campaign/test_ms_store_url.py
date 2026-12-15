from google_sdk import sdk_client, query
from google.ads.googleads.errors import GoogleAdsException

cid = "3166448003"
client = sdk_client()
ad_group_id = "201618683964"  # PyRe | Local Python Execution
ad_group_resource = f"customers/{cid}/adGroups/{ad_group_id}"

print("=== TESTING VALIDATE_ONLY: Direct Microsoft Store Final URL ===")
# Test 1: Updating or creating an RSA with Final URL = Microsoft Store
ms_url = "https://apps.microsoft.com/detail/9mzpg0lszs31"

op = client.get_type("MutateOperation")
ad_op = op.ad_group_ad_operation.create
ad_op.ad_group = ad_group_resource
ad_op.status = client.enums.AdGroupAdStatusEnum.PAUSED
ad_op.ad.final_urls.append(ms_url)
rsa = ad_op.ad.responsive_search_ad
rsa.path1 = "pyre"
rsa.path2 = "gpu"

headlines = [
    "PyRe GPU on Windows",
    "Local Python Execution",
    "Python GPU & CPU Workloads",
    "NVIDIA CUDA Acceleration",
    "Download on Microsoft Store",
    "Hardware Resource Budgets",
    "CPU + GPU Execution Strategy",
    "Local Script Runner",
    "Python VRAM & RAM Controls",
    "No Remote Compute Needed",
    "Run Receipts & Live Console",
    "Free Up CPU Bottlenecks",
    "PyRe by JE Horizon",
    "Python Multiprocessing Tool",
    "Local Compute for Windows",
]
descriptions = [
    "Run Python scripts locally with CPU, GPU & CUDA acceleration. Download on Microsoft Store.",
    "Monitor CPU, RAM, GPU & VRAM in real-time. Full execution control with zero cloud fees.",
    "Choose coordinated CPU + GPU strategies or CPU fallback. Built for heavy Python workloads.",
    "Get PyRe GPU on Windows from the official Microsoft Store. Free download.",
]

for h in headlines:
    a = client.get_type("AdTextAsset")
    a.text = h
    rsa.headlines.append(a)

for d in descriptions:
    a = client.get_type("AdTextAsset")
    a.text = d
    rsa.descriptions.append(a)

req = client.get_type("MutateGoogleAdsRequest")
req.customer_id = cid
req.mutate_operations.append(op)
req.partial_failure = False
req.validate_only = True  # NEVER APPLIES, ONLY VALIDATES

service = client.get_service("GoogleAdsService")
try:
    service.mutate(request=req)
    print("SUCCESS: Google Ads API accepted Microsoft Store as final URL in validate_only mode!")
except GoogleAdsException as exc:
    print(f"FAILED: Google Ads API rejected with:")
    for err in exc.failure.errors:
        print(f"  Error: {err.error_code} - {err.message}")
except Exception as e:
    print(f"Error: {e}")
