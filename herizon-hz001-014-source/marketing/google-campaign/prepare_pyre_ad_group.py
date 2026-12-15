"""
PyRe GPU Google Ads Staging & Asset Preparation Tool.
Target: PyRe | Local Python Execution (Ad Group ID: 201618683964, Campaign: 24227564609)
Customer ID: 316-644-8003 (JE Horzion)
Destination: https://apps.microsoft.com/detail/9mzpg0lszs31

STRICT SAFETY:
- All assets, ads, criteria, and campaigns remain strictly PAUSED.
- By default, performs dry-run / validate_only checks.
"""
import os
import sys
import json
from pathlib import Path
from PIL import Image
from google_sdk import sdk_client, query
from google.ads.googleads.errors import GoogleAdsException

CID = "3166448003"
CAMPAIGN_ID = "24227564609"
AD_GROUP_ID = "201618683964"
MS_STORE_LANDING_URL = "https://apps.microsoft.com/detail/9mzpg0lszs31"

PYRE_HEADLINES = [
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

PYRE_DESCRIPTIONS = [
    "Run Python scripts locally with CPU, GPU & CUDA acceleration. Download on Microsoft Store.",
    "Monitor CPU, RAM, GPU & VRAM in real-time. Full execution control with zero cloud fees.",
    "Choose coordinated CPU + GPU strategies or CPU fallback. Built for heavy Python workloads.",
    "Get PyRe GPU on Windows from the official Microsoft Store. Free download.",
]

HEAVY_PYTHON_GPU_KEYWORDS = [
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
    "local python machine learning runner",
    "python resource allocation manager",
]

def check_image_dimensions(image_path: str):
    p = Path(image_path)
    if not p.exists():
        return False, f"File not found: {image_path}"
    try:
        with Image.open(p) as img:
            w, h = img.size
            ratio = w / h
            size_kb = p.stat().st_size / 1024
            return True, {
                "path": str(p.resolve()),
                "filename": p.name,
                "width": w,
                "height": h,
                "ratio": round(ratio, 2),
                "size_kb": round(size_kb, 1),
                "is_square": 0.95 <= ratio <= 1.05,
                "is_landscape": 1.75 <= ratio <= 2.05,
            }
    except Exception as e:
        return False, f"Invalid image {image_path}: {e}"

def stage_pyre_creative(client, validate_only=True):
    ad_group_resource = f"customers/{CID}/adGroups/{AD_GROUP_ID}"
    ops = []

    # 1. Responsive Search Ad with MS Store Landing Page
    op = client.get_type("MutateOperation")
    ad_op = op.ad_group_ad_operation.create
    ad_op.ad_group = ad_group_resource
    ad_op.status = client.enums.AdGroupAdStatusEnum.PAUSED
    ad_op.ad.final_urls.append(MS_STORE_LANDING_URL)
    rsa = ad_op.ad.responsive_search_ad
    rsa.path1 = "pyre"
    rsa.path2 = "gpu"

    for h in PYRE_HEADLINES:
        a = client.get_type("AdTextAsset")
        a.text = h
        rsa.headlines.append(a)

    for d in PYRE_DESCRIPTIONS:
        a = client.get_type("AdTextAsset")
        a.text = d
        rsa.descriptions.append(a)

    ops.append(op)

    # 2. Add Heavy Python & CPU/GPU Keywords
    for term in HEAVY_PYTHON_GPU_KEYWORDS:
        for match in ["EXACT", "PHRASE"]:
            op_kw = client.get_type("MutateOperation")
            crit_op = op_kw.ad_group_criterion_operation.create
            crit_op.ad_group = ad_group_resource
            crit_op.status = client.enums.AdGroupCriterionStatusEnum.PAUSED
            crit_op.keyword.text = term
            crit_op.keyword.match_type = getattr(client.enums.KeywordMatchTypeEnum, match)
            ops.append(op_kw)

    req = client.get_type("MutateGoogleAdsRequest")
    req.customer_id = CID
    req.mutate_operations.extend(ops)
    req.partial_failure = False
    req.validate_only = validate_only

    service = client.get_service("GoogleAdsService")
    res = service.mutate(request=req)
    return res

if __name__ == "__main__":
    mode = sys.argv[1] if len(sys.argv) > 1 else "validate"
    print(f"Connecting to Google Ads customer {CID}...")
    c = sdk_client()
    if mode == "validate":
        try:
            stage_pyre_creative(c, validate_only=True)
            print("GOOGLE_ADS_STAGING_VALIDATED: All copy, Microsoft Store landing URL, and 24 heavy Python/GPU keywords validated successfully with zero errors!")
        except GoogleAdsException as exc:
            print("Validation failed:")
            for e in exc.failure.errors:
                print(f"  {e.error_code}: {e.message}")
    elif mode == "check-image" and len(sys.argv) > 2:
        ok, info = check_image_dimensions(sys.argv[2])
        print(json.dumps({"ok": ok, "info": info}, indent=2))
