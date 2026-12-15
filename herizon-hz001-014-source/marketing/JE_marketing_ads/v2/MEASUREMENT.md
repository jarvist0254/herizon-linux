# Pilot measurement and stop rules

The $450/month ceiling is a maximum, not an instruction to spend it. Ads remain off until `LAUNCH_READINESS.json` is supported by current evidence and the owner authorizes spend.

## Proposed first pilot after launch

- Search: one contractor missed-call text-back campaign; up to $90 initial flight.
- Meta: one website leads campaign, one audience/ad set, two materially different hooks; up to $60 initial flight.
- Maximum initial pilot: $150. The remaining $300 requires a review of tracking, qualified demand and the emerging cohort before allocation. No automatic renewal or budget increase.
- Use campaign total/lifetime caps where available in the actual account. If unavailable, calculate daily controls for the selected dates and verify the maximum exposure before launch. An alert alone is not a cap. Taxes/other charges must fit inside the total ceiling.
- Search starting geography remains a combined test across DFW, Houston, Phoenix, Atlanta and Tampa/Orlando, subject to keyword volume and service coverage. Do not create a campaign per metro. No reserved brand budget without evidence of brand search demand.
- Use explicit contractor text-back intent; do not buy homeowner repair terms. Phrase/exact starting terms: missed call text back for contractors; missed call text back plumber; contractor SMS answering; missed call follow up software. Review actual search terms.
- Initial negative candidates: employment jobs, salary, careers, DIY, how to repair, repair parts, free download. Do not blanket-exclude “free” when offering a free trial or “Jarvis” when it may be a brand query.
- Do not impose an arbitrary 28–54 age ceiling. Verify the audience controls actually available. Creative and signup qualification must identify a contractor business owner.

## The events

1. `waitlist_confirmed`: successful server acknowledgment, not the button click. Organic diagnostic only during waitlist.
2. `qualified_trial_started`: correct service area/use case, real business, card-on-file trial successfully created. Use the appropriate mapped standard event in each ad platform.
3. `onboarding_activated`: forwarding configured and an eligible test produces caller reply plus owner alert.
4. `first_paid_invoice`: successful first post-trial payment, excluding zero-value trial invoices, retries and duplicates.
5. `retained_paid_60d`: same acquired customer still paying after 60 paid days. Cohorts are judged only when mature.

Record the same opaque event ID in browser/server representations of one conversion. Prove one platform receipt, not two, if Pixel/CAPI are both used. Do not place phone numbers, email addresses, message text, tokens, or other customer information in URLs or ad event logs. Use test events and synthetic identifiers for acceptance.

Use `cohort-input.csv` with `source/measure.cjs` to calculate outcomes. One row is one channel/cohort and observation date; do not mix immature and mature paid conversion windows.

## Review/stop rules (also binding on Spend Guard)

- Immediately recommend PAUSE for broken conversion tracking, wrong prices/availability, wrong destination, out-of-scope audience, or a cap breach. The operator reviews actual account controls; bots do not secretly change spend.
- At $30 per channel with zero qualified trials: pause expansion and inspect search terms/audience, landing flow and event delivery. Zero conversions means CPA is undefined, not zero. Resume only after a written diagnosis; the existing pilot cap still applies.
- Stop at each initial channel cap even if a dashboard is delayed. A good click-through rate does not authorize more spend.
- Inspect health daily in the first three live days; make performance decisions at the seven-day review or a spend trigger, whichever comes first. Avoid repeated edits based on tiny samples.
- Do not use the first 30 days to declare paying CAC good or bad when the trial has not reached its first invoice.
- Review on day 7 and after the first paid cohort matures; all claims of a winner must include sample size and acquisition/retention window.

## Economics

Trial CPA = ad spend / qualified trials. Paying CAC = ad spend / first paid customers. Neither is zero when its denominator is zero.

Expected paying CAC = trial CPA / observed mature trial-to-paid fraction. $80 trials imply $320 ad CAC at an illustrative 25% conversion. Hitting $120 at $80/trial requires at least 66.7% conversion before other acquisition expenses.

Contribution per paid month = actual subscription revenue less SMS, voice, model, hosting allocation, payment fees and variable support. Maximum affordable CAC = contribution per month times the chosen payback horizon, less onboarding acquisition costs. The owner must select the horizon and supply real costs; the old $80/$120 thresholds are not validated targets.

If an illustrative $120 ad-CAC ceiling and 25% mature trial-to-paid conversion were selected, the derived trial-CPA ceiling would be $30. This is scenario math, not evidence of profitability.

References: [Google budget limits](https://support.google.com/google-ads/answer/2375454?hl=en), [budget changes and total budgets](https://support.google.com/google-ads/answer/10487143?hl=en).
