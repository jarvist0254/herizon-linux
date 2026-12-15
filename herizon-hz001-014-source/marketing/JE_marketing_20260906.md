# JE Horizon marketing campaign

**Updated:** 2026-09-06  
**Entity:** J.E. Herizon LLC (DBA JE Horizon)  
**Ads:** HOLD.

## Live status (this pass)

Sites match **waitlist copy**. They are not a launch. Do not tell anyone SMS or voice is live.

**Launch gate (all three, in order):**

1. A real missed call produces a **delivered** US SMS (Twilio still `pending_verification`).
2. Checkout totals match **$49 / $79 + caps** (Starter 150/600/40/0 voice; Pro 400/1800/80 voice min/120 drafts; overage $0.35 until $40 then hard stop).
3. The owner spend approval.

Until then: **Ads remain HOLD.** Budget ceiling **$450/month**. First flight only after the gate: Search $90 + Meta $60.

### Hosts (copy, not a ship claim)

| Host | Role |
|---|---|
| https://jehorizon.com | Parent. Waitlist contractor SKU $49/$79. Qovaryx paused. /apps/ coming soon. |
| https://leadrescue.jehorizon.com | Contractor waitlist. Join waitlist CTAs. No public card-now trial. |
| https://cmd.jehorizon.com | App + /pricing. Waitlist. `/price-book` is login-gated — not a public or ad URL. |

### Auth walls (verified)

Unauthenticated POST `cmd.jehorizon.com/api/billing/checkout` and `/api/leads` = **401**. `/price-book` redirects to login.

## Offer (one product)

| Tier | Price | Includes | Hard caps / month |
|---|---:|---|---|
| **Starter** | **$49** | SMS text-back, owner alerts, job inbox, qualification drafts | 150 conversations · 600 SMS segments · 40 AI drafts · **0 voice** |
| **Pro** | **$79** | Starter + after-hours voice, inbound photos, quote drafts (you send) | 400 conversations · 1,800 segments · 80 voice min · 120 drafts |

After the cap: stop auto-texting. Optional overage **$0.35** per extra conversation (Pro also $0.35/voice minute) until **$40**, then hard stop.

Do not advertise $29 Line, $29 Desk, Rescue+, Pro Bundle, live SMS, live voice, 30-day card-now trial, SOC 2, HIPAA, or store listings.

**Public URLs only:** jehorizon.com · leadrescue.jehorizon.com (waitlist) · cmd.jehorizon.com and /pricing · jehorizon.com/apps/ (coming soon) · qovaryx.jehorizon.com (paused).  
Do not send people to getleadrescue.com or /price-book.

## Creative to upload (after the gate)

Folder: `E:\JE_marketing_ads\` (copy on Desktop).

| File | Use |
|---|---|
| `jehorizon-square.jpg` | Meta 1:1 |
| `jehorizon-wide.jpg` | Meta/Google landscape |
| `jehorizon-story.jpg` | Stories/Reels 9:16 |
| `jehorizon-pro-square.jpg` | Pro variant |

`line-*` and `desk-*` assets are quarantined under `JE_marketing_ads/_quarantine_line_desk/`. Do not upload them.

Copy: `JE_marketing_ads/v2/ad-copy.json` (waitlist block only). `trial_HOLD` stays unpublished.

## Targeting (after the gate)

US owner-operators across blue-collar trades. Sell **missed-call follow-up**, never homeowner repair keywords.

## Organic (owner must click — not done from this machine)

Paste pack: `JE_marketing_ads/FB_PAGE_AMEND.md` and `TRUST_RECORD.md`.

- YouTube **@J.E.HERIZONLLC** still says shop gadgets. Paste the software bio.
- BBB is still Discount Store A- / not accredited. Change category later. Do not fake accreditation.
- Trustpilot is still 0 reviews + store blurb. Paste the software description.

Google last crawled the homepage **2026-08-31** (before $49/$79 waitlist copy). Sitemaps were resubmitted 2026-09-06. `/about/` is now a software about page so gadget About snippets have a replacement URL. Ads remain HOLD.
