# Completed fields and quality gate

September 8, 2026. One campaign, three product ad groups, one $10 USD average daily budget. Everything remains paused.

## Field audit

| Field | Result |
|---|---|
| Campaign identity, channel, account, currency | Explicit and verified through SDK |
| Budget and ownership | $10 average daily; exactly one campaign references the budget |
| Campaign/group/ad/positive-keyword status | All PAUSED; no activation schedule |
| Country and location option | United States, presence only |
| Language | English |
| Networks | Google Search; Display and Search partners excluded |
| Bidding | Manual CPC, $0.75 initial group bids |
| Product separation | Lead Rescue, PyRe and FilePerch in individual ad groups |
| Headlines | 15 unique per product, every slot filled, character limits passed |
| Descriptions | 4 unique per product, every slot filled, character limits passed |
| Availability statement | Product-specific preview/waitlist headline pinned to position 1 |
| Final URL | Explicit, relevant product page; all three return HTTP200 with correct titles |
| Mobile final URL | Explicit same responsive product page; no invented mobile destination |
| Display paths | Both fields filled for each ad |
| Tracking template | {lpurl}; no unrelated inherited external redirect |
| Tracking suffix | Campaign UTM and Google ValueTrack fields; no customer PII |
| Sitelinks | 6 per product, with link text, final URL, mobile URL and both description lines |
| Callouts | 4 product-specific callouts per group |
| Business name | JE Horizon, campaign asset attached and PAUSED |
| Business logo | Exact Desktop/fb profile.png, 1254x1254 PNG, attached and PAUSED |
| Keywords | 24 positive keywords across exact/phrase matches; paused |
| Negative keywords | Campaign and product exclusions provided |
| Legacy account inheritance | 15 obsolete retail sitelink/callout associations paused; original assets preserved |
| GA4 account linkage | Existing property and Ads customer link confirmed through SDK |

These are responsive Search ads. The following are deliberate choices, not unfinished required fields: no third-party tracking template parameters; no separate mobile site; no age/gender restrictions; no remarketing list; no phone-call asset or Google-hosted lead form; no shopping feed; no price/promotion asset advertising an unlaunched offer; no Display/video inventory; no arbitrary activation/end date. Structured snippets and product imagery are not required for this selected text-ad format and were not filled with invented facts or generic stock art.

All new asset associations are also paused. A later authorized activation must review the intended hierarchy explicitly; the tooling contains no enable command. Product-copy availability must be refreshed when releases actually ship.

## 9.0+ standard: honest status

The requested threshold is greater than 9/10. **No Google 9/10 Quality Score or Excellent Ad Strength is claimed.** The last SDK response reports Ad Strength PENDING for all three ads and no action items yet. Quality Score is not established by populating fields, and a self-assigned number would not certify performance.

The completed editorial checks cover: product/search-intent alignment, clear next step, truthful availability, specific supported features, varied copy, complete assets, valid destinations/anchors, legible existing branding, clean tracking, and enforced budget/pause boundaries. Original imagery is the user's supplied logo; no synthetic product screenshots, unsupported performance guarantees, invented testimonials, or misleading purchase CTA were added.

Remaining quality acceptance is the actual Google review/Ad Strength result, any resulting correction, and later served-history Quality Score if the owner separately authorizes activation. Current paused-draft completeness is verified; an overall 9.0+ quality/performance verdict remains **NOT_ESTABLISHED**. Keep that distinction in future handoffs.

Google references: [Ad Strength](https://support.google.com/google-ads/answer/9921843), [Quality Score](https://support.google.com/google-ads/answer/6167123), [Search ad fields](https://support.google.com/google-ads/answer/7684791), [sitelink inheritance](https://support.google.com/google-ads/answer/2375416), [business logo requirements](https://support.google.com/adspolicy/answer/12499303).
