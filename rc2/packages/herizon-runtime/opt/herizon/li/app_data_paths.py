"""Fixed source/installed App Packs data locations; no environment or cwd search."""
from pathlib import Path
import stat

INSTALLED_CATALOG_PATH = Path('/opt/herizon/app-packs/catalog.json')
INSTALLED_LOCK_PATH = Path('/opt/herizon/app-packs/app_sources.lock.json')
INSTALLED_EXTENSIONS_PATH = Path('/var/cache/herizon/app-packs/app-pack-extensions.json')


def default_asset_path(source_paths, installed_path):
    """Choose the first existing declared source asset, then the fixed runtime one.

    Only ENOENT advances to the next location. Existing invalid, unreadable,
    directory or linked assets never become a reason to silently load another
    cohort. Explicit API paths bypass this default selector entirely.
    """
    for path in (*source_paths, installed_path):
        path = Path(path)
        try:
            info = path.lstat()
        except FileNotFoundError:
            continue
        if not stat.S_ISREG(info.st_mode):
            raise ValueError('Default App Packs data must be a regular file')
        return path
    # Preserve the reader's normal missing-file refusal at the declared runtime
    # path. There is no home, current-directory or network fallback.
    return Path(installed_path)
