# Marketing gap closure — September 6, 2026

**Local campaign package corrected and verified. Paid launch is still blocked.** “Closed” below applies to the specified artifact or finding; it does not mean that live service delivery, billing, account controls or public publication have passed.

## Current deliverables

- Plan: `E:\JE_marketing.md`.
- Current package: `E:\JE_marketing_ads\v2\`.
- Ten static designs, each exported as SVG, PNG and JPG: four Line ratios in waitlist and held-trial states, plus Desk Starter and Pro feed designs.
- Twelve silent MP4s with matching caption files: 15- and 6-second Line edits in vertical, square and landscape, for the two availability states.
- Exact Google/Meta copy, measurement policy, a cohort input sheet/calculator, optional Gemini/Grok shot briefs and an explicit launch-evidence checklist.
- Corrected `E:\grok-bot\JE_HORIZON_BOTS.md` and `E:\JE_marketing_ads\FB_PAGE_AMEND.md`.
- Six-file isolated website patch at `E:\JE_marketing_review\site-patch\`.

## Review findings and dispositions

| Finding | Disposition and evidence |
|---|---|
| Landscape headline/body overlap | CLOSED in replacement layouts. All 34 static/scene SVGs pass offline text collision and boundary checks. |
| Quote headline paired with $29 Starter | CLOSED. Desk Starter creative describes inbox/qualification; Desk Pro quote creative is $49/mo. |
| Google description over 90 characters | CLOSED. All 18 final headline/description strings pass their limits. |
| SMS Starter suggests voice answering | CLOSED in ads and briefs: primary promise is missed-call text-back; voice is assigned to Pro. |
| Waitlist mixed with live trial offer | CLOSED in package. Separate `waitlist/` and `trial-HOLD/` exports, with card/billing disclosures on future trial material. |
| “Not a missed job” and unsupported recovery/timing promises | CLOSED in current ads and briefs. Website timing/reliability and revenue-scenario corrections are STAGED, not published. |
| Synthetic phone behavior, neon/holographic props | CLOSED by replacing the old creative family with original typography and illustrative message sequences. Original files remain for history. |
| Video lacks brand, explanation, price and CTA | CLOSED. Complete reply/owner-alert narrative and end card; all essential meaning is on screen. |
| Missing vertical motion and feed exports | CLOSED. Dedicated 9:16 videos and 4:5 statics; other ratios composed individually. |
| Audio quality/music rights unknown | RESOLVED for v2 by deliberate silent exports; no third-party music or narration. Old audio is not approved. |
| Wrong parent-site CTA | CLOSED. Line creatives use leadrescue.jehorizon.com; Desk uses cmd.jehorizon.com. |
| Unverified October 1 LSA billing hook | CLOSED by holding/removing it from current campaign and bot briefs. No claim that the policy cannot exist. |
| Inconsistent names on public pages | STAGED. Six-file patch covers inspected Line/Desk sources. Source hashes preserved; public publication still required. |
| $80 trial CPA / $120 paid CAC contradiction | CLOSED in measurement policy. Correct cohort conversion math; old targets removed as validated goals. |
| Revenue treated as margin | CLOSED in plan; actual cost and retention inputs remain UNKNOWN. Website calculator disclosure correction is STAGED. |
| $10/day treated as $300/month | CLOSED. Initial proposed flight is $90 Search + $60 Meta, with verified caps required before launch. The $450 monthly ceiling is not spend authorization. |
| Too many untested campaigns/metros/brand budget | CLOSED in proposed design: one campaign per channel, combined test candidates, no reserved brand spend without demand evidence. |
| Blanket Advantage+ eligibility and arbitrary age cap | CLOSED in briefs. Actual account controls still need inspection. |
| Conflicting stop rules and zero-conversion math | CLOSED. One policy, $30 zero-trial review trigger, channel caps, day-7 review and mature paid-cohort checks. Zero denominator remains undefined. |
| Ad tracking and budget receipts absent | OPEN: account/platform acceptance is not available from a document or GA tag. Exact required evidence is in LAUNCH_READINESS.json and MEASUREMENT.md. |
| Product proof absent | OPEN: Twilio was directly observed In review and prohibits messaging until approval. v2 is explicitly illustrative. |
| Gemini/Grok entitlement and credit balance | NOT_VERIFIED, optional for this package. Prepared bounded shot briefs; no generation credits spent or API plan assumed. |
| Page refresh draft asks for token in chat | CLOSED in the working draft. Use an authenticated admin session or configured secret storage. No tokens were requested or retained. |
| Public privacy page still says $32 / Draft for review | Price correction STAGED. Policy accuracy and final approval remain OPEN. Live browser confirmed the page renders. |
| Public FAQ asserts automatic consent / “No grey areas” | Claim correction STAGED. Actual consent and opt-out acceptance remain OPEN. |

## Verification actually performed

- Ten JPG dimensions; matching editable sources present; 34 SVG text layouts checked for overlap and frame escape.
- All twelve video streams: dimensions, 24 fps, intended duration, silent-track status and complete FFmpeg decode. Caption cue timelines cover the intended duration without gaps.
- Eighteen Google character-limit checks and six meaningful calculator cases, including zero conversions, immature cohorts and invalid negative input.
- Visual inspection of final square, feed, story and landscape layouts, Desk price/feature variants and video scene sheets. These videos are held graphics with deliberate scene cuts. This is not an Ads Manager preview or a hardware-phone playback test.
- Website patch: six source/staged hashes, four TSX syntax parses, six JSON-LD parses, two inline JavaScript parses, offline Line previews at 390 and 1440 pixels.
- Local evidence: `v2\qa\verification.json`, `v2\qa\layout-checks.json`, `site-patch\qa\verification.json`.
- Desktop synchronization is documented separately in `E:\JE_marketing_review\desktop-mirror-receipt.json`; rely on its recorded file counts and hashes, not this document's existence.

## Remaining launch work and evidence needed

1. **Carrier:** approved toll-free SMS registration, then actual eligible missed call → delivered reply → caller response → owner alert, plus opt-out acceptance. Branded calling approval is a different service.
2. **Consent and privacy:** verify the actual opt-in evidence, sender text and suppression behavior; reconcile the public privacy/terms with real controller, storage, retention and cancellation behavior. The source currently makes claims this marketing run did not certify. [Twilio's messaging policy](https://www.twilio.com/en-us/legal/messaging-policy) requires consent evidence and opt-out handling; caller-ID possession alone is not acceptance evidence here.
3. **Billing:** test-mode proof of the advertised tier, price, trial, first invoice timing and cancellation. Any live payment test requires its own authorization. Do not assume SMS STOP cancels a Stripe subscription without observing that behavior.
4. **Destination and identity:** review/promote the staged website patch through the existing project workflow, finish a Desk build/placement check, then verify published content. Review remaining comparison/research claims before buying traffic. Publish the prepared Page identity changes only with the owner's publication approval.
5. **Measurement and spend:** receive/deduplicate conversion events, inspect actual caps and placements, and obtain approval of the precise creative/flight. No ads or public posts were activated.

No Factory worker, bot, subscription, live call, payment or production deployment was started by this closure run. The earlier review remains historical; v2 and this evidence map describe the current local package.
