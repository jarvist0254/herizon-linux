import sys
sys.path.insert(0, "vm-lab")
from guest_console import main

main([
    "which xsetroot feh nitrogen hsetroot xloadimage",
    "lspci -k 2>/dev/null | grep -A2 -i vga; grep -i -E 'vboxvideo|vmwgfx|modesetting|fbdev|vesa' /var/log/Xorg.0.log 2>/dev/null | head -8",
])
