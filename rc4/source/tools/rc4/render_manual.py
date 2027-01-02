"""Render the RC4 English guide as a self-contained searchable HTML page.

Requires markdown-it-py in the build environment. No network assets are used.
"""
from html import escape
from pathlib import Path
import re

from markdown_it import MarkdownIt

directory = Path(__file__).resolve().parent / "manual"
source = (directory / "USER_MANUAL.md").read_text(encoding="utf-8")
pieces = re.split(r"\n(?=## )", source)
renderer = MarkdownIt("commonmark", {"html": False}).enable("table")
sections = []
for piece in pieces[1:]:
    heading = piece.splitlines()[0][3:]
    slug = re.sub(r"[^a-z0-9]+", "-", heading.lower()).strip("-")
    sections.append((heading, slug, renderer.render(piece)))
links = "".join(f'<li><a href="#{slug}">{escape(title)}</a></li>' for title, slug, _ in sections)
body = "".join(f'<section id="{slug}">{content}</section>' for _, slug, content in sections)
page = """<!doctype html>
<html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Herizon Linux 1.2.4.1-rc.4 — User Manual</title>
<style>
:root { color-scheme: light dark; font-family: system-ui, sans-serif; line-height: 1.6; }
body { max-width: 76rem; margin: auto; padding: 1rem; }
header, nav, main { padding: 1rem; }
header { border-bottom: 2px solid #22838a; }
input { font: inherit; width: min(30rem, 90%); padding: .5rem; }
button { font: inherit; padding: .5rem; }
section { margin: 2rem 0; border-bottom: 1px solid #888; }
pre { white-space: pre-wrap; overflow-wrap: anywhere; padding: 1rem; border: 1px solid #888; }
code { font-family: ui-monospace, monospace; }
a { color: light-dark(#075e70, #8de4ef); }
[hidden] { display: none !important; }
</style></head><body>
<header>__INTRO__
<label for="manual-search">Search this guide</label><br>
<input id="manual-search" type="search" autocomplete="off">
<button id="manual-clear" type="button">Clear</button>
<span id="search-status" role="status" aria-live="polite"></span>
</header><nav aria-label="Manual sections"><h2>Contents</h2><ol>__LINKS__</ol></nav>
<main id="manual-doc">__BODY__</main>
<script>
(() => {
  const input = document.getElementById('manual-search');
  const status = document.getElementById('search-status');
  const sections = Array.from(document.querySelectorAll('#manual-doc section'));
  function search() {
    const term = input.value.trim().toLocaleLowerCase();
    let count = 0;
    sections.forEach(section => {
      const match = !term || section.textContent.toLocaleLowerCase().includes(term);
      section.hidden = !match;
      if (match) count++;
    });
    status.textContent = term ? count + ' matching sections' : '';
  }
  input.addEventListener('input', search);
  document.getElementById('manual-clear').addEventListener('click', () => {
    input.value = ''; search(); input.focus();
  });
})();
</script></body></html>
"""
page = page.replace("__INTRO__", renderer.render(pieces[0]))
page = page.replace("__LINKS__", links).replace("__BODY__", body)
(directory / "manual.html").write_text(page, encoding="utf-8", newline="\n")
