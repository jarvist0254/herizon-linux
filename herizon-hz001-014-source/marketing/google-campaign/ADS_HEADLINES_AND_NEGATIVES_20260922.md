# Google Ads fix: Poor ad strength, more headlines, negative keywords

Written 2026-09-22 before the weekly usage limit. Do this next. Do not raise the budget.

## Hard money cap

Account `3166448003`.

| Campaign | ID | Status when this was written | Daily |
|---|---|---|---|
| JE Horizon \| Line US only | `24276706955` | Enabled, Eligible | $1.00 |
| JE Horizon \| Store global | `24271230870` | Enabled, Eligible | $2.28 |
| Old mixed campaign | `24227564609` | **Removed** | $0 |
| HVAC experiment | `24266138524` | Paused. Do not enable. | $14.28 paused |

Enabled total **$3.28/day**. Google bills at most daily × 30.4 = **$99.71** in a full month. End date on both live campaigns: **2026-10-22**. Do not add a third enabled budget.

Line lands on `https://line.jehorizon.com/` and is United States only (`geoTargetConstants/2840`).

Store ads land on Microsoft Store. Google accepted these URLs:

| Ad group | Final URL |
|---|---|
| FilePerch \| Store | `https://apps.microsoft.com/detail/9NQXV7HD0MMX` |
| OmniHorizon \| Store | `https://apps.microsoft.com/detail/9NJSG0QJ7WCF` |
| PyRe GPU \| Store | `https://apps.microsoft.com/detail/9MZPG0LSZS31` |
| Wittlet \| Store | `https://apps.microsoft.com/detail/9PD8F625136L` |

## Why Google says Poor

Responsive search ads need **up to 15 headlines** (30 characters each) and **4 descriptions** (90 characters each). The four Store ads were created with **6 headlines and 2 descriptions**. That is why strength is Poor. Line US only was created with 15 headlines and 4 descriptions already (`line_only_campaign.py`). Fix the Store campaign first.

Do not pause the campaigns to edit. Add headlines and descriptions on the existing responsive search ads. Keep status Enabled.

Client: `marketing/.venv-google/Scripts/python.exe` and `google_sdk.sdk_client()`.

## Store headlines to add

Each line is already counted. Max 30. Do not include "developed by", company boilerplate, or a political line. Pin nothing.

### FilePerch

Already live: Find the file on your PC / Free Microsoft Store app / First month is free / Your files stay here / Same search, same file / No cloud upload

Add these 9:

1. Search this PC, not the cloud
2. Open the real file
3. Hash the bytes first
4. Name, path, or topic
5. Duplicates without deleting
6. Works if Everything is off
7. No file leaves the machine
8. Free download
9. Thirty days, full search

Descriptions to add (90 max). Two already exist. Add:

- Type a fragment of the name or what the document was about. The same query returns the same file.
- It will not launch an exe from a search hit, and it will not follow a shortcut into a credential store.

### OmniHorizon

Already live: The shop, on one PC / Free Microsoft Store app / First month is free / Inventory and invoices / Scan a barcode / No per-seat fee

Add:

1. Quotes on your own PC
2. The job file stays here
3. Stock that is running out
4. Phone camera barcode
5. One flat monthly price
6. Not a seat rental
7. Search your own files
8. Free download
9. Thirty days, everything on

Descriptions to add:

- Parts, the quote, the invoice, and the file that proves the job. All of it on one PC.
- The assistant answers from your database and your files, not from a rented inbox.

### PyRe GPU

Already live: Run it on your GPU / Free Microsoft Store app / First month is free / CUDA, ROCm, or Arc / Local Python jobs / No token meter

Add:

1. The job stays on the box
2. Pinned per-device env
3. CPU fallback if no GPU
4. A receipt for every run
5. NVIDIA, AMD, or Intel
6. No per-token cloud bill
7. Free download
8. Thirty days, full catalog
9. Then $3.99 a month

Descriptions to add:

- Point a job at the GPU in the machine. The next job does not inherit the last job's wheels.
- Each run gets its own folder and a receipt: what ran, which stack, which device.

### Wittlet

Already live: A desktop companion / Free Microsoft Store app / First month is free / Answers stay on the PC / Works on a normal PC / Offline writing help

Add:

1. Ten characters, your color
2. Ask it to write
3. Look at a file you have
4. Close the lid, still yours
5. Not a workstation tax
6. Free download
7. First month is free
8. Then $0.99 a month
9. Or $12 for the year

Descriptions to add:

- A small companion on the desktop. The question is not sent away to be billed per token.
- Ten characters and your color. It runs on a normal PC, not only a workstation.

## Line headlines

Line US only (`24276706955`) already has 15 headlines and 4 descriptions. Do not add another ad. If Google still marks that one Poor, replace the weakest headlines in place. Do not create a second Line campaign.

## Negative keywords

Add at campaign level, phrase match, negative. One list per campaign. Do not add these as positive keywords.

### Both campaigns

jobs, hiring, salary, career, resume, internship, glassdoor, indeed, login, sign in, support phone, phone number, crack, keygen, torrent, free download serial, reddit, wikipedia, definition, what is, course, tutorial class, certification, university, textbook

### Store global only (extra)

contractor crm, missed call, hvac receptionist, plumbing crm, answering service, qovaryx, lead rescue, line je horizon

Those queries belong to Line, not the Store apps.

### Line US only (extra)

gpu, cuda, python install, file search, find my files, desktop pet, avatar, character, microsoft store, wittlet, fileperch, pyre, omnihorizon, qovaryx

### Do not negate

free, trial, download, windows, microsoft store, local, offline. Those are the offer.

## How to apply when the limit resets

1. Read the four Store responsive search ads. Append headlines until each ad has 15, and descriptions until each has 4. Update the ad. Do not remove the final URL.
2. Create campaign criteria with `negative = true` and phrase match for the lists above.
3. Read back: campaign `24276706955` and `24271230870` still Enabled, daily budgets still 1,000,000 and 2,280,000 micros, end date still 2026-10-22.
4. Do not enable `24266138524`. Do not recreate `24227564609`.

Python that already works: `marketing/.venv-google`. Customer id `3166448003`.
