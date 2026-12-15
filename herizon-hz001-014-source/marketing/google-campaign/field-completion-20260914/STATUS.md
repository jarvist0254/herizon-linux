# Field completion — product images attached, review pending

Customer 316-644-8003, campaign 24227564609. Provider readback saved in final-readback.json and assets-readback.json.

## Verified applied

- All four groups: 15 headlines, four descriptions, both display paths, desktop/mobile final URLs, explicit tracking template and URL suffix, product/audience/stage custom parameters.
- All four groups: 20 sitelinks (both descriptions, desktop/mobile URLs), 20 callouts, one structured snippet with ten relevant values. All sitelink destination URLs and section anchors were checked against live HTTP 200 pages. Twenty is the published sitelink association maximum; ten snippet values is the filled value set, not a claim that every possible snippet header is applicable.
- Business name JE Horizon is enabled at campaign level, under review. Search supports campaign/account business identity, not separate business-name fields on each RSA.
- Business logo enabled and ELIGIBLE: exact Desktop fb profile.png, 1254x1254, SHA256 A4038645BAF837B7A0545D8E9E4279D2434CB7C2F95E8BEFC49AC43CE3A90DA2. Google can display the square source in a circular mask; source artwork was not altered.
- Call asset: public support number +19104799321 from https://jehorizon.com/support/. Enabled, under review. Call conversion reporting disabled; no artificial conversion target created. No claim of 24-hour staffing.
- Price asset: three annual software subscriptions, linked at campaign level: Wittlet USD12/year, PyRe USD29.99/year, FilePerch USD29.99/year. Prices checked on live product pages. Enabled, under review. Exact prices, no fabricated sale qualifier. This is not a guarantee of checkout or delivery acceptance.
- Asset associations enabled for use. Campaign, four ad groups and four ads remain PAUSED. USD10 average daily budget, Manual CPC and Search-only network unchanged. No paid delivery activated.
- No deletions this pass. Original asset/link status backups retained.

## Product images — updated after user approval

User approved deterministic resizing/padding of copies. Twenty product images were formatted, visually inspected, validated by Google, uploaded and attached as ENABLED AD_IMAGE assets. Fresh readback: all twenty PENDING review. Campaign, four groups and four ads remain PAUSED; USD10 average daily budget unchanged.

- Wittlet: 12 images, including all ten characters and square/landscape application screenshots.
- FilePerch: four images, search and storage screenshots in square/landscape formats.
- PyRe: two images, square/landscape workbench screenshot.
- Lead Rescue: two fresh illustrative contractor-business scenes, square and landscape, generated with the built-in image tool. Uploaded unchanged with AI provenance and explicit IS_SYNTHETIC advertiser attestation, verified by readback. Both pending Google review. No testimonials, real-customer claims, fake UI or SMS claims. Prompts and provenance: LEAD_IMAGE_PROMPTS.md. Saved files: images/lead-rescue-owner-square.png and images/lead-rescue-office-landscape.png.
- The two Wittlet landscape character associations were removed to retain twenty images. Original images and Google asset records remain intact; links can be recreated from replaced-image-links.json. Current image evidence: final-images-readback.json; mutation: lead-image-mutation.json. Verification command: attach_lead_rescue_images.py verify.

The initial twenty images were formatted to 1200x1200 or 1200x628 using proportional resizing/padding, with originals hash-verified unchanged. Eighteen remain attached. The two added Lead Rescue PNGs are 1254x1254 and 1734x907; generated provenance is retained. No labels, promotional claims or logos painted over images. Historical formatting manifest and contact sheet: images/manifest.json and images/contact-sheet.jpg; these show the initial selection, not the final substitutions. Current Lead Rescue dimensions and hashes: lead-image-manifest.json.

Every product group now has square and landscape images. Review acceptance and eventual serving are not guaranteed. Do not mark the whole advertising launch ready: prior landing-page inconsistencies and conversion/delivery verification remain open.

## Applicable vs unsupported fields

- No fake promotion/discount dates or codes. No current campaign offer supporting those fields was identified.
- No mobile app-store asset: these are Windows products and contractor mobile apps remain coming soon.
- No fabricated Google-hosted lead form or webhook: delivery/integration and consent must be approved before creating a new collection flow.
- No unverified business-location asset or personal residential address exposure.
- No arbitrary schedules, tracking redirects or customizers merely to replace optional blanks. No false price qualifiers; exact prices intentionally leave the qualifier unset.
- CTR, Quality Score, conversion rate, CPA and ROAS are measured outcomes, not editable fields. Zero delivery history cannot establish performance.
- Brand, phone and price review still pending. Logo eligible does not mean a paused ad is serving.

## References

- https://support.google.com/google-ads/answer/12497613 — Search business identity at account/campaign level.
- https://support.google.com/google-ads/answer/9566341 — Search image shapes and campaign-wide 20-image maximum.
- https://support.google.com/google-ads/answer/12073962 — up to 20 sitelinks.
- https://support.google.com/adspolicy/answer/10347108 — product-image restrictions, including logo/text overlays.

Earlier AUDIT_20260914.md describes the previous four-sitelink pass. This status supersedes its asset counts and association status, not its tracking/landing-page launch warnings.
