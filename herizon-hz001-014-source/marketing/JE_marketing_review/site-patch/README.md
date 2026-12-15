# Website corrections prepared for review

September 6, 2026. These six files are isolated copies. No production source or website was changed by this patch preparation.

## Included corrections

- Complete Line/Desk naming in the inspected navigation, product cards and footers, including split HTML/JSX labels and customer-facing CCC labels.
- Remove unmeasured 60-second/41-second timing and absolute reliability claims from the Line page and structured descriptions.
- Associate the illustrative quote draft with Desk Pro; retain the current listed prices and waitlist.
- Label the revenue calculator as a scenario and its output as before job costs and taxes. Remove the claim that a $400 job necessarily pays for a year.
- Remove the unsupported claim that a missed call proves SMS permission, and the unverified industry adoption statement in structured FAQ data.
- Remove the obsolete $32 tier from the privacy page. Its existing “Draft for review” marker remains because this patch does not certify the privacy policy.

## Review evidence

`marketing-copy.patch` is the exact diff. `source-manifest.json` records every current-source and proposed-file hash. Original bytes are preserved in `originals/`. Proposed files are under `files/`.

`qa/verification.json` confirms the six live sources were unchanged when checked, all proposed hashes match, four TSX files parse, six JSON-LD blocks parse, and two inline JavaScript blocks parse. The Line page was rendered offline at 390 and 1440 pixels with no horizontal page overflow. `qa/line-390.png` and `qa/line-1440.png` show those previews. External fonts, analytics and all other network requests were blocked during preview. This is not a full Desk build, real-device test or public deployment acceptance.

## Promotion handoff

1. Review the diff alongside the active Grok/site work. Re-measure each original hash before applying. If any differs from `source-manifest.json`, stop this patch application and rebase the relevant edits; do not overwrite concurrent work.
2. `E:\Lead_rescue\landing-deploy\` is the documented Line source of truth. Its `landing/` counterpart is a mirror. Apply changes through the repository's normal isolated branch/review workflow, reconcile the mirror as that workflow requires, and run the normal site checks.
3. For Desk, run its project build and preview the longer Line/Desk names in the actual app/navigation at mobile and desktop sizes. Only TSX parsing was performed here.
4. Confirm actual consent collection and opt-outs, privacy/controller/data-handling facts, cancellation behavior and any retained competitor or research claims before treating the destination as ready for paid traffic.
5. Obtain approval for the exact proposed publication, deploy through the existing site process, then verify the public pages and conversion flow. Keep campaigns off until the remaining launch evidence passes.

The patch removes unsupported certainty; it does not implement a consent system or certify legal compliance. The actual onboarding process must be verified against [Twilio's messaging policy](https://www.twilio.com/en-us/legal/messaging-policy), including consent evidence, sender identification and opt-outs.
