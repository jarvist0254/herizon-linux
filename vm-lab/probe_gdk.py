import sys
sys.path.insert(0, "vm-lab")
from guest_console import main

main([
    "which gdk-pixbuf-thumbnailer ristretto eog",
    "python3 -c 'import gi; gi.require_version(\"GdkPixbuf\",\"2.0\"); "
    "from gi.repository import GdkPixbuf; "
    "p=GdkPixbuf.Pixbuf.new_from_file(\"/usr/share/backgrounds/herizon/herizon-wallpaper-official.png\"); "
    "print(\"LOAD-OK\", p.get_width(), p.get_height())'",
])
