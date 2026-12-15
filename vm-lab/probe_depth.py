import sys
sys.path.insert(0, "vm-lab")
from guest_console import main

main([
    "grep -i -E 'depth|visual|bpp|framebuffer' /var/log/Xorg.0.log | head -12",
])
