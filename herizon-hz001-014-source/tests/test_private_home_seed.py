"""Exercise the image recipe's private XDG directory seed for fresh profiles."""
from __future__ import annotations

import os
import shlex
import shutil
import stat
import subprocess
from pathlib import Path

import pytest

from li.file_manifest import FileManifest
from li.os_assistance_preferences import PreferencesStore


_RECIPE = Path(__file__).resolve().parents[1] / "os_image" / "build_iso.sh"
_BEGIN = "# BEGIN herizon private XDG seed"
_END = "# END herizon private XDG seed"


def _recipe_fragment() -> str:
    recipe = _RECIPE.read_text(encoding="utf-8")
    assert _BEGIN in recipe and _END in recipe, "the build recipe has no bounded private-XDG seed"
    start = recipe.index(_BEGIN) + len(_BEGIN)
    end = recipe.index(_END, start)
    return recipe[start:end]


@pytest.mark.skipif(os.name != "posix", reason="recipe shell and private POSIX modes require Linux")
def test_recipe_seed_survives_umask_for_fresh_profile_and_real_stores(tmp_path):
    fragment = _recipe_fragment()
    skel = tmp_path / "etc" / "skel"
    image_home = tmp_path / "home" / "herizon"
    unrelated = skel / ".config" / "keep.conf"
    unrelated.parent.mkdir(parents=True)
    unrelated.write_text("preserve vendor defaults\n", encoding="utf-8")
    image_file = image_home / "Documents" / "keep.txt"
    image_file.parent.mkdir(parents=True)
    image_file.write_text("preserve image-owned content\n", encoding="utf-8")

    fragment = fragment.replace("/etc/skel", shlex.quote(str(skel)))
    fragment = fragment.replace("/home/herizon", shlex.quote(str(image_home)))
    subprocess.run(
        ["/bin/sh", "-eu", "-c", "umask 0002\n" + fragment],
        check=True,
        capture_output=True,
        text=True,
    )

    seeded = (
        skel / ".cache",
        skel / ".local",
        skel / ".local" / "state",
        image_home / ".cache",
        image_home / ".local",
        image_home / ".local" / "state",
    )
    for directory in seeded:
        info = directory.stat()
        assert stat.S_IMODE(info.st_mode) == 0o700
        assert info.st_uid == os.geteuid()

    assert unrelated.read_text(encoding="utf-8") == "preserve vendor defaults\n"
    assert image_file.read_text(encoding="utf-8") == "preserve image-owned content\n"

    new_home = tmp_path / "home" / "new-user"
    new_home.mkdir()
    for name in (".cache", ".local"):
        shutil.copytree(skel / name, new_home / name, symlinks=True)

    preferences = PreferencesStore(new_home / ".local" / "state" / "herizon")
    loaded = preferences.load()
    assert loaded.core_enabled is True
    assert loaded.chat_show is True
    assert stat.S_IMODE((new_home / ".local" / "state" / "herizon").stat().st_mode) == 0o700

    manifest = FileManifest(new_home / ".local" / "state", new_home / ".cache")
    try:
        assert manifest._database.is_file()
        for directory in (manifest._state_index_dir, manifest._cache_index_dir):
            assert stat.S_IMODE(directory.stat().st_mode) == 0o700
            assert directory.stat().st_uid == os.geteuid()
    finally:
        manifest.close()
