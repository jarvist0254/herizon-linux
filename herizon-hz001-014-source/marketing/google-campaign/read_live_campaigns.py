"""Read-only Google Ads snapshot for customer 3166448003. No mutations."""
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from google_sdk import sdk_client

QUERY = """
SELECT
  campaign.id,
  campaign.name,
  campaign.status,
  campaign.advertising_channel_type,
  campaign_budget.amount_micros,
  metrics.cost_micros
FROM campaign
WHERE campaign.status != 'REMOVED'
"""


def main():
    client = sdk_client()
    service = client.get_service("GoogleAdsService")
    rows = []
    for batch in service.search_stream(customer_id="3166448003", query=QUERY):
        for row in batch.results:
            rows.append({
                "id": str(row.campaign.id),
                "name": row.campaign.name,
                "status": row.campaign.status.name,
                "channel": row.campaign.advertising_channel_type.name,
                "daily_budget_usd": row.campaign_budget.amount_micros / 1_000_000,
                "cost_usd": row.metrics.cost_micros / 1_000_000,
            })
    print(json.dumps(rows, indent=2))


if __name__ == "__main__":
    main()
