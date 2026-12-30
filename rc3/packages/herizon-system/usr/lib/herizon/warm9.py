"""Package an optional one-shot XFCE cache hint. No application is launched."""
import os
from pathlib import Path
import stat
import sys
import time

APPS = {
    'atril.desktop': 'atril', 'org.gnome.Evince.desktop': 'evince',
    'thunar.desktop': 'thunar', 'org.xfce.mousepad.desktop': 'mousepad',
    'org.xfce.ristretto.desktop': 'ristretto',
    'xfce4-taskmanager.desktop': 'xfce4-taskmanager',
    'xfce4-terminal.desktop': 'xfce4-terminal',
}


def private_read(path, limit):
    fd = os.open(path, os.O_NOFOLLOW | os.O_NONBLOCK | os.O_RDONLY)
    try:
        st = os.fstat(fd)
        if stat.S_ISREG(st.st_mode) and st.st_uid == os.getuid() and st.st_size <= limit:
            return os.read(fd, limit).decode('utf8', 'replace')
        return ''
    finally:
        os.close(fd)


def ranked(text):
    usage = {}
    for line in text.splitlines():
        fields = line.split(':')
        if len(fields) != 3 or fields[0] not in APPS:
            continue
        if not all(0 < len(v) <= 20 and v.isascii() and v.isdigit() for v in fields[1:]):
            continue
        count, stamp = map(int, fields[1:])
        if count >= 2:
            usage[APPS[fields[0]]] = (count, stamp)
    return sorted(usage, key=usage.get, reverse=True)[:3]


def hint(name):
    if name not in APPS.values():
        return
    fd = os.open('/usr/bin/' + name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    try:
        st = os.fstat(fd)
        if (stat.S_ISREG(st.st_mode) and st.st_uid == 0 and st.st_mode & 0o111
                and not st.st_mode & 0o6022 and st.st_size):
            os.posix_fadvise(fd, 0, min(st.st_size, 1048576), os.POSIX_FADV_WILLNEED)
    finally:
        os.close(fd)


def run(snapshot):
    flag = Path.home()/'.config/herizon/warm-apps'
    if private_read(flag, 16).strip() != 'on':
        return
    os.nice(15)
    time.sleep(90)
    items = ranked(private_read(Path.home()/'.cache/xfce4/appfinder/frecency', 131072))
    for name in items:
        if private_read(flag, 16).strip() != 'on':
            return
        state = snapshot()
        if state['mode'] != 'auto' or state['constrained']:
            return
        if os.getloadavg()[0] > max(0.5, len(os.sched_getaffinity(0)) * 0.25):
            return
        try:
            hint(name)
        except OSError:
            continue


def integrate(system, runtime, change):
    target = system/'usr/lib/herizon/warm9.py'
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(Path(__file__).read_bytes())
    desktop = system/'etc/xdg/autostart/herizon-app-warming.desktop'
    desktop.parent.mkdir(parents=True, exist_ok=True)
    desktop.write_text("""[Desktop Entry]
Type=Application
Name=Herizon application cache
Comment=Optionally warm frequent XFCE apps after login when system load is low
OnlyShowIn=XFCE;
Exec=/usr/bin/python3 -I -B /usr/lib/herizon/warm9.py
Terminal=false
""")


if __name__ == '__main__':
    sys.path.insert(0, '/opt/herizon')
    from li.adaptive import snapshot
    try:
        run(snapshot)
    except OSError:
        pass
