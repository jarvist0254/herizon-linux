"""Root helper: selected APT transaction survives closure of its GUI caller."""
import os
import sys
from pathlib import Path

from li.app_packs import install_pack, load_catalog, packages_for_pack


def main():
    if len(sys.argv) != 2:
        raise SystemExit('Select one app pack')
    pack = sys.argv[1]
    catalog = load_catalog('/opt/herizon/app-packs/catalog.json')
    packages_for_pack(pack, catalog)
    logs = Path('/var/log/herizon/app-packs')
    logs.mkdir(parents=True, exist_ok=True, mode=0o755)
    # The image creates this root-owned directory. Child stdout/stderr use a
    # regular file rather than a GUI-owned pipe, so closing Qt cannot interrupt
    # an approved dpkg transaction through a broken output pipe.
    fd = os.open(logs/(pack+'.log'), os.O_RDWR | os.O_CREAT | os.O_TRUNC | os.O_NOFOLLOW, 0o644)
    os.dup2(fd, 1)
    os.dup2(fd, 2)
    code = 0
    try:
        install_pack(pack, catalog=catalog)
    except Exception as exc:
        print('Offline package installation failed: '+str(exc), file=sys.stderr, flush=True)
        code = 1
    finally:
        length = os.lseek(fd, 0, os.SEEK_END)
        if length > 262144:
            os.lseek(fd, -262144, os.SEEK_END)
            tail = os.read(fd, 262144)
            os.lseek(fd, 0, os.SEEK_SET)
            os.write(fd, b'[Earlier installer output truncated]\n'+tail)
            os.ftruncate(fd, 262144+len(b'[Earlier installer output truncated]\n'))
        os.close(fd)
    return code


if __name__ == '__main__':
    raise SystemExit(main())
