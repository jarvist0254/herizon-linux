# Google Ads release preparation — 2026-09-15

## Applied and verified

Customer 3166448003; campaign 24227564609. All 188 operations passed Google validate-only and were applied atomically. Receipt: mutation-receipt.json. Fresh read-back: verify-*.json and summary.json.

Campaign remains PAUSED, all five ad groups and their ads remain PAUSED, and the existing USD 10 average daily budget is unchanged. Nothing was launched.

New group: **Qovaryx | Options Analysis & Automation**, ID **200267071836**.

- 15 headlines, four descriptions, desktop/mobile destination, both display paths, tracking template, UTM suffix and product/audience/stage parameters verified.
- 20 sitelinks, each with both descriptions and desktop/mobile URLs. All 20 destinations returned HTTP 200; fragment targets checked.
- 20 callouts and one structured snippet with 10 values.
- Two uploaded real application images: 1200x1200 and 1200x628, visually checked. Source and hash in copy-and-targets.json.
- Corporate business name, circular logo and call asset are inherited from the campaign; associations verified. This is JE Horizon corporate identity, not a fabricated Qovaryx identity.
- Investment Services and Avid Investors audience segments added in Observation mode. Observation measures audiences; it does not restrict delivery to them.
- Exact/phrase search keywords plus irrelevant-intent negatives added. All newly created positive keywords are PAUSED.

## Five-product targeting

| Group | Search intent strengthened |
| --- | --- |
| Lead Rescue / CMD | Blue-collar trade business owners; contractor, HVAC, plumbing, electrical and roofing business software |
| PyRe | Python developers and local workload/execution tooling |
| FilePerch | Tech-savvy Windows users seeking semantic file search and organization |
| Wittlet | Cute, private local-AI desktop companions |
| Qovaryx | Options analysis, strategy tools and trading-automation software |

Existing targeting was preserved, not replaced wholesale. Full additions and negatives are in copy-and-targets.json. Campaign negatives were checked: careers, jobs, salary, crack, home repair service, keygen, pirated, torrent. No direct conflict with the new positive keywords. No shared negative lists exist; the account negative criterion is a content label, not a keyword list.

## Asset allocation changes

Two Wittlet image associations (muse-glacier-square and jester-glacier-square) were removed to allocate two image slots to Qovaryx. Original assets remain recoverable; removed association details are in replaced-image-links.json. Campaign-associated group image total remains 20: Wittlet 10, FilePerch 4, PyRe 2, Lead Rescue 2, Qovaryx 2.

The existing three-product price asset was detached from campaign level and associated only with PyRe, FilePerch and Wittlet. It still contains the existing multi-product prices. Qovaryx and Lead Rescue no longer inherit it. No Qovaryx price, discount, app-store listing, physical location or unsupported offer was invented.

## Release gates — not completed by this change

- Google policy approval is NOT confirmed. Immediate new-ad read-back returned UNKNOWN; validation is not approval. Check the policy decision before launch.
- Qovaryx public downloads are paused. Copy points to research/release updates, not immediate availability. Verify the release-list submission flow end to end before paying for traffic; HTTP checks do not prove form completion.
- The earlier four Terms sitelink appeals remain a separate issue; no duplicate appeal was filed here. Their resolution was not rechecked in this final pass.
- No conversion event or checkout was exercised end to end. Existing account conversion warnings and product price/checkout consistency require a launch check.
- Performance metrics and ad strength cannot be promised or optimized from this paused configuration alone. No spend or conversion performance claim is made.
- Optional asset types without a real applicable offer remain intentionally unset. This is not a claim that every possible Google Ads field is populated.

## User-controlled activation

Before releasing each product: confirm availability, price, policy approval, working conversion tracking and current copy. To deliver, the campaign, selected group, selected ad AND selected positive keywords must be enabled. Enabling the group alone will not enable paused ads/keywords. Leave unreleased groups paused. No activation or budget increase was performed.

## Recheck

From the marketing directory:

```powershell
.\.venv-google\Scripts\python.exe -W ignore google-campaign/qovaryx_release_20260915.py verify
```

Do not rerun apply: the script deliberately rejects a campaign where the fifth group already exists. Do not rerun older four-group-only mutation scripts against this state.
