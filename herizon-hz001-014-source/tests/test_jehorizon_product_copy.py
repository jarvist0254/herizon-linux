"""Structural contract for JE Horizon product pages (shipped HTML, not a mock)."""
from __future__ import annotations

from pathlib import Path

import pytest

SITE = Path(r"E:\jehorizon-llc\public")


@pytest.fixture(scope="module")
def pages() -> dict[str, str]:
    if not SITE.is_dir():
        pytest.skip("JE Horizon public tree is not on this machine")
    return {
        "home": (SITE / "index.html").read_text(encoding="utf-8"),
        "local": (SITE / "local" / "index.html").read_text(encoding="utf-8"),
        "files": (SITE / "files" / "index.html").read_text(encoding="utf-8"),
        "os": (SITE / "os" / "index.html").read_text(encoding="utf-8"),
    }


def test_three_named_product_sections_exist_and_are_linked(pages):
    home = pages["home"]
    assert 'id="jarvis-for-windows"' in home
    assert 'id="windows-file-intelligence"' in home
    assert 'id="jarvis-linux"' in home
    assert 'href="/local/"' in home
    assert 'href="/files/"' in home
    assert 'href="/os/"' in home
    assert "JARVIS for Windows" in home
    assert "Windows File Intelligence" in home
    assert "JARVIS Linux / Local Intelligence Distro" in home


def test_local_page_is_jarvis_for_windows_and_not_a_marvel_sku(pages):
    local = pages["local"]
    assert 'id="jarvis-for-windows"' in local
    assert "<title>JARVIS for Windows" in local
    assert 'name="description"' in local
    assert "Not a Marvel" in local or "Marvel" in local
    assert "installer is not posted" in local.lower() or "Installer not posted" in local
    assert "available for download today" not in local.lower()


def test_files_page_never_invents_paths_and_has_no_installer(pages):
    files = pages["files"]
    assert 'id="windows-file-intelligence"' in files
    assert "Windows File Intelligence" in files
    assert "never invented" in files
    assert "No public installer" in files


def test_os_page_is_jarvis_linux_roadmap_without_iso(pages):
    os_page = pages["os"]
    assert 'id="jarvis-linux"' in os_page
    assert "JARVIS Linux" in os_page
    assert "Herizon Linux" in os_page
    assert "No ISO" in os_page
    assert "ISO is available" not in os_page
    assert "released consumer OS" in os_page.lower() or "not a released" in os_page.lower()
