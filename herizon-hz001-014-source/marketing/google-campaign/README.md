# One JE Horizon campaign — prepared and paused

**Latest field completion:** [current status](field-completion-20260914/STATUS.md). All four groups have 20 sitelinks, 20 callouts and a 10-value snippet. Twenty images are attached: 12 Wittlet, 4 FilePerch, 2 PyRe and 2 Lead Rescue. Each group has square and landscape imagery. Lead Rescue scenes are explicitly labeled synthetic in the API; review remains pending. Business identity, support call, annual-price and image assets enabled while campaign/groups/ads remain paused. Do not report the whole advertising launch ready.

**September 14 update:** now four paused groups, including Wittlet, with refreshed ads and eight Observation audience criteria. Budget unchanged. Read [current audit](AUDIT_20260914.md); use `refresh_20260914.py verify`. The September 8 three-group commands and descriptions below are historical; do not use them to recreate or overwrite the campaign.

Created September 8, 2026 through the official Google Ads Python SDK. Live readback: VERIFIED_PAUSED. No campaign was enabled.

Final asset pass: each product ad has 15 headlines, 4 descriptions, 6 sitelinks with both description lines, and 4 callouts. JE Horizon business name and the user's exact Desktop JE logo are attached. All asset associations are paused. See [field audit and honest quality status](FIELD_AND_QUALITY_REVIEW.md). Google Ad Strength remains PENDING; 9.0+ quality is not yet established.

Fifteen obsolete retail account-level sitelink/callout associations were paused to prevent inherited shopping claims in the software ads. Their original resource names and previous status are recorded in legacy-account-asset-associations.json; the asset records were preserved. Older campaign statuses and budgets were not edited.

[Open the three product ad groups](https://ads.google.com/aw/adgroups?campaignId=24227564609&ocid=7849426981&authuser=1)

| Setting | Live configuration |
|---|---|
| Customer | 316-644-8003, JE Horzion (existing account spelling) |
| Campaign | JE Horizon \| Search \| Lead Rescue + PyRe + FilePerch |
| Campaign ID | 24227564609 |
| Budget | One $10 USD average daily budget for the entire campaign |
| Product subdivisions | FilePerch, PyRe, Lead Rescue — three ad groups, not three campaigns |
| Delivery | Campaign, three groups, three ads, and all 24 positive keywords PAUSED |
| Network | Google Search only; Display and Search partners off |
| Location | United States, physical presence option |
| Language | English |
| Bidding | Manual CPC, initial $0.75 bid per group; no conversion-based automated bidding |
| Keywords | Exact and phrase product-intent terms; group-specific and campaign negatives |
| Audiences | No customer lists or remarketing audiences uploaded; no age/gender restrictions |
| Tracking | Product URLs plus static campaign UTM fields and Google ValueTrack IDs |

The budget is shared by all three groups inside the one campaign. There is no per-group $10 allocation and no reserved equal split. Google can distribute spend unevenly if this is later enabled. It remains OFF until separately authorized.

Google's daily budget is an **average**, not a $10 hard daily ceiling: most campaigns may spend up to $20 on a day at this setting, with a $304 monthly limit at an unchanged $10 average daily budget. The current paused configuration produces no ad delivery. See [Google spending limits](https://support.google.com/google-ads/answer/10486637) and [budget overview](https://support.google.com/google-ads/answer/10486536).

## Product targeting and claims

- Lead Rescue: contractor owners seeking missed-call text-back and lead follow-up software. Excludes homeowner repair queries. Links to leadrescue.jehorizon.com. Current ad copy says waitlist/carrier review.
- PyRe: Python users seeking a local workload execution harness and resource planning. Excludes the game, funeral/cremation, and unrelated type-checker intent. Links to jehorizon.com/pyre/. No guaranteed acceleration claims; release preparation is explicit.
- FilePerch: Windows users seeking local AI/semantic file search. Excludes unrelated fishing, contractor calls, and recovery-service intent. Links to jehorizon.com/files/. Current copy describes the private alpha.

The account creation request passed Google's validate_only check before the atomic mutation. This is not a guarantee of later ad policy approval. Update availability statements only after the product releases are accepted; no public-ready claims were invented from the hoped-for launch time.

## Google SDK and access

Python environment: ../.venv-google. Official google-ads 31.4.0 (API v25), google-analytics-admin, and google-analytics-data are installed; requirements.lock.txt records the full environment.

Existing Google Cloud CLI remains installed. Enabled googleads.googleapis.com, analyticsadmin.googleapis.com, and analyticsdata.googleapis.com on the existing je-service-488702 Cloud project. No Factory, distribution, or Fly app was started or redeployed.

The former Auton Dropshipper integration is archived at D:\project_cold\auton dropshipper. Its user OAuth client is deleted. The working SDK uses the existing service-account key from .secrets/secrets_with_ga4.json and developer token from fly_secrets.env, read into memory. Secrets were not copied into this project. Keep that credential source available or migrate it deliberately to an approved secret store.

With the user's explicit approval, jehorizon-ga4-reader@je-service-488702.iam.gserviceaccount.com was granted **Standard** access to customer 316-644-8003. No manager-account or administrator role was granted. This account has direct customer access, so the SDK omits the manager login header. Its existing GA4 read access remains in use.

## Analytics findings

Live SDK reads confirm GA4 property 525908317, stream 13662911171, measurement ID G-4GZEL4PVYX, and the existing link to Ads customer 3166448003. The existing Ads link has personalization enabled; no privacy/link settings were changed.

The existing key-event list contains purchase plus first_visit, page_view, session_start, scroll, and user_engagement. Those engagement events are not evidence of qualified leads or sales. This task did not change conversion definitions, send synthetic visitor events, or claim end-to-end purchase tracking passed. The paused campaign uses Manual CPC. Before a later activation, use accepted signup/purchase outcomes for measurement and confirm the current product destinations.

## Commands from the marketing directory

```powershell
.\.venv-google\Scripts\python.exe google-campaign\google_sdk.py offline
.\.venv-google\Scripts\python.exe google-campaign\google_sdk.py inspect
.\.venv-google\Scripts\python.exe google-campaign\google_sdk.py verify
.\.venv-google\Scripts\python.exe google-campaign\inspect_analytics.py
.\.venv-google\Scripts\python.exe -m unittest discover -s google-campaign -p test_pause_guard.py -v
```

The create-paused command refuses duplicate campaign names and validates remotely before creation. It is already created; use verify. There is no enable command, activation scheduler, automatic budget increase, or operation that edits older campaigns. Four focused guard tests pass. live-receipt.json records the live pause/budget/targeting readback; analytics-readback.json records property/link configuration.

References: [official Python SDK](https://developers.google.com/google-ads/api/docs/client-libs/python/), [campaign creation](https://developers.google.com/google-ads/api/docs/campaigns/create-campaigns), [service account setup](https://developers.google.com/google-ads/api/docs/get-started/make-first-call).
