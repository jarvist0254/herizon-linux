# Herizon Linux landing page

This is a static GitHub Pages candidate for `jarvist0254/herizon-linux`. It uses the official logo and wallpaper copied from `desktop-integration/branding/`; the desktop screenshot panel is intentionally omitted until the 1.2.0-rc1 installed system has qualified visual evidence.

The page describes a release candidate and links to the source repository. It does not offer an ISO download yet. Add the release link only after the installed-system acceptance records and matching artifact hashes are available. Keep the page's unqualified wording and NOT CHECKED statuses synchronized with those records.

## Preview

Open `index.html` directly or serve this directory with any static HTTP server. No build step or client-side JavaScript is required. Google Fonts are an optional enhancement; the page falls back to system fonts when offline.

## GitHub Pages

Configure Pages to publish the `/website` directory from the chosen branch, or copy these static files to the publishing root in a separately reviewed change. The canonical URL and Open Graph image currently assume `https://jarvist0254.github.io/herizon-linux/`. Publishing is intentionally outside this preparation task.

## Claim and evidence notes

- Debian 13, Xfce, amd64, optional CPU-based Qwen3, AI off by default, 226 selections (30 core and 196 optional across 10 packs), and the pinned developer/security versions come from the current candidate sources.
- The signed APT repository is not described as live. The proposed GitHub Pages endpoint is `https://jarvist0254.github.io/herizon-linux/apt/`; it remains unavailable until the signed fixture is verified locally and the production endpoint is checked after publication.
- BIOS/UEFI installation, persistent account/data, and hardware support are not claimed as passed on this page.
