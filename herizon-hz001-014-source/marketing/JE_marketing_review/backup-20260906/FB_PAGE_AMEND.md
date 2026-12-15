# JE Horizon Facebook page — amend pack

**Page:** https://www.facebook.com/people/JE-Horizon/61584722069784/  
**Also:** https://www.facebook.com/profile.php?id=61584722069784  
**Checked:** 2026-09-06 from this machine (public, not logged in)

This file is paste-ready for Meta Business Suite **or** Graph API once a Page access token exists.

---

## Live page (wrong)

| Field | Live now | Should be |
|---|---|---|
| Intro | Curated home, kitchen & lifestyle products. Useful finds at honest prices. Free shipping on orders $24.99+. | Software company. Line, Desk, Qovaryx, local Windows apps. |
| Category | **Discount Store** | **Software company** (or Computer company) |
| Email | admin@jehorizon.com | **support@jehorizon.com** |
| Website | jehorizon.com | jehorizon.com (keep) |
| Followers | 3 | — |
| Visible post | 13 Mar 2026 affiliate: 23% commission, jehorizon.com/affiliate/register | Hide/unpublish. Pin the apps post below. |

Linked Meta properties still on store copy:

- Instagram: https://www.instagram.com/jeherizonllc
- Threads: https://www.threads.net/@jeherizonllc — “Useful home & lifestyle finds.”

Do **not** turn Meta ads on until Line SMS is live (`JE_marketing.md` §2).

---

## Why this Grok session cannot write the page yet

- No Facebook / Meta MCP in Grok Build. Connected tools: Gmail, Calendar, Drive, Tasks, Search Console.
- `E:\.env` has Discord-shaped `APPLICATION_ID` / `CLIENT_ID` / `PUBLIC_KEY`, LinkedIn, Twilio, Cloudflare — **no** `FACEBOOK_*` / Graph / Page token.
- Graph `GET /61584722069784` returns OAuth 104: *An access token is required*.
- Lead Rescue social outreach has `include_facebook=False` with comment **account banned**.
- Meta for Business mail lands on **admin@jehorizon.com** (forwarded to Gmail). That proves a Business account exists. It is not an API token.

“We have apps” = Meta developer apps in your Facebook login. They are not wired into this CLI.

---

## Paste this in Page settings (About)

**Name:** JE Horizon (keep)

**Category:** Software company  
(If Facebook forces a second category: Computer company. Not Discount Store. Not Shopping & retail.)

**Intro / short about** (keep under ~150 characters):

```
North Carolina software. JE Horizon Line (missed-call receptionist), JE Horizon Desk (job desk), Qovaryx, and local Windows apps.
```

**About / description:**

```
J.E. Herizon LLC (DBA JE Horizon) builds software in Raeford, North Carolina.

JE Horizon Line — missed-call receptionist for contractors. Site live; SMS waitlisted until US texting is on. Starter $29/mo, Pro $49/mo.

JE Horizon Desk — job desk for that receptionist. Waitlist. Starter $29/mo, Pro $49/mo. Pair $49. Pro Bundle $79.

Qovaryx — local-first stock and options analysis for Windows. Invite-only.

Windows File Intelligence, Local Intelligence, and Herizon Linux — coming soon.

Support: support@jehorizon.com
https://jehorizon.com
```

**Email:** support@jehorizon.com  
**Website:** https://jehorizon.com  
**Do not list:** admin@, affiliate/register, free shipping, Discount Store, Lead Rescue as a public name, model-vendor names, SOC 2, BBB, fake reviews.

---

## Pin this post (then hide the 13 Mar affiliate post)

```
JE Horizon builds software — not a catalog.

JE Horizon Line — missed-call receptionist for contractors. $29/mo Starter, $49/mo Pro. Waitlist until US texting is live.
https://leadrescue.jehorizon.com

JE Horizon Desk — job desk. Same prices. Pair $49. Pro Bundle $79.
https://cmd.jehorizon.com

Qovaryx — local Windows market instrument. Invite-only.
https://qovaryx.jehorizon.com

Local apps (Windows File Intelligence, Local Intelligence, Herizon Linux) — coming soon.
https://jehorizon.com

Support: support@jehorizon.com

The old affiliate / dropship program is retired. Do not sign up at /affiliate/register.
```

Creative: upload `E:\JE_marketing_ads\line-square.jpg` (or `line-wide.jpg`). Do not use store product photos.

**Hide** the 13 Mar 2026 “23% commission” post (trash if Facebook lets you). Do not boost it.

---

## Graph API (this session will run it)

Need a **Page** access token (not a user token) for page `61584722069784` with:

`pages_show_list` · `pages_read_engagement` · `pages_manage_metadata` · `pages_manage_posts` · `pages_manage_engagement`

Optional: `business_management`

### How to mint it from your Meta app (2 minutes)

1. Open [Graph API Explorer](https://developers.facebook.com/tools/explorer/)
2. Top-right: pick **your** app (not “Graph API Explorer” if you have a JE Horizon / Qovaryx / Line app).
3. **Generate Access Token** → add the permissions above → continue as the Facebook user that **admins the JE Horizon Page**.
4. GET `me/accounts` → Submit.
5. Copy the `access_token` on the **JE Horizon** row (long `EAAG…` / `EAA…` string). That is the Page token.
6. Paste it in this chat as one line. I will put it in `E:\.env` as `FACEBOOK_PAGE_ACCESS_TOKEN` + `FACEBOOK_PAGE_ID=61584722069784` and PATCH the page.

If `/me/accounts` is empty, the logged-in user is not a Page admin. Switch to the admin account (the one that receives Meta mail at admin@jehorizon.com).

### Calls I will make (do not run these with a user token)

```
POST /v21.0/61584722069784
  about, description, emails=["support@jehorizon.com"], website=https://jehorizon.com
  category_list as Facebook allows

GET /v21.0/61584722069784/posts
POST /{old-affiliate-post-id}  is_hidden=true

POST /v21.0/61584722069784/feed
  message=<pin copy>
  published=true
```

Then pin in Page settings (Graph pin is unreliable on new Pages).

---

## Same copy, other Meta surfaces (do after FB About)

| Surface | Handle | Change |
|---|---|---|
| Instagram | @jeherizonllc | Bio = software intro above. Link = jehorizon.com |
| Threads | @jeherizonllc | Same. Kill “Useful home & lifestyle finds.” |

Trustpilot / BBB still say Discount Store from the store era. Do not edit those from this session unless you say so.
