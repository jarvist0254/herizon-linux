# JE Horizon campaign v2

**Current status: waitlist. Paid launch remains on hold.** The current approved-for-review set is in `waitlist/`. The `trial-HOLD/` exports advertise future live trial terms and must remain unpublished until service, checkout, tracking and spend approval pass.

## What is here

- Ten static designs, each as editable SVG, PNG and JPG: four Line ratios in each availability state plus Desk Starter/Pro 4:5 waitlist designs.
- Twelve silent MP4s: 15-second explainers and 6-second cutdowns in vertical, square and landscape, for waitlist and held trial states.
- Matching SRT text files. The essential message, price, CTA and example disclosure are also burned into the video.
- `ad-copy.json`: exact Google and Meta copy and Desk tier facts.
- `MEASUREMENT.md`, `cohort-input.csv`, `source/measure.cjs`: one consistent pilot policy and working calculations.
- `LAUNCH_READINESS.json`: external evidence still required before paid use.
- `VIDEO_PRODUCTION_BRIEFS.md`: prepared Gemini/Grok shot briefs for optional future footage.
- `qa/`: exported checks and review images. `asset-manifest.json`: current file inventory.
- [Gap closure status](E:/JE_marketing_review/GAP_CLOSURE_STATUS.md): completed corrections and exact external launch work.
- [Website correction handoff](E:/JE_marketing_review/site-patch/README.md): isolated diff and previews; publication pending.

## Open these first

- [Line feed](waitlist/line-feed.jpg)
- [Line vertical explainer](waitlist/line-story-15s.mp4)
- [Line vertical cutdown](waitlist/line-story-6s.mp4)
- [Line landscape](waitlist/line-wide.jpg)
- [Desk Starter](waitlist/desk-starter-feed.jpg)
- [Desk Pro](waitlist/desk-pro-feed.jpg)

These are original typographic/vector creatives with explicitly illustrative message sequences. They are not screenshots of a shipping phone UI, live delivery recordings or customer proof. The narrative does not promise response time or a booked job. The video uses deliberate scene cuts and is intentionally silent; no voice/music license is required for these exports. Do not assume added platform music has commercial ad rights.

## Art direction and editing

Ink blue, white, pale blue and a restrained violet accent. Bahnschrift headlines; Segoe UI body. One concrete problem and next step, consistent tier pricing, no neon/holographic props. Text is editable in SVG and the source generator. Do not stretch ratios or reprocess typography through an image model.

The 9:16 frame leaves upper/lower space for placement chrome. This does not replace a real Ads Manager preview; check each chosen placement before publication. Broad targeting/performance has not been validated by appearance.

## Rebuild locally

The source uses the bundled Node runtime with `sharp` and installed FFmpeg. Set NODE_PATH to the bundled node_modules directory returned by Codex workspace dependencies. Run `source/build-creatives.cjs` first, then `source/build-videos.cjs`, then `source/verify.cjs`. Running the image builder resets the manifest; always finish with the video builder and verification.

Fonts were rendered using installed Windows system fonts; font files are not redistributed. SVGs require those fonts or an intentional replacement for identical editable rendering. Final JPG/PNG/MP4 files do not require font installation.

Original source assets remain outside v2 for history and are superseded. No paid campaign, public post, product deployment, live call or payment was performed to create this package.
