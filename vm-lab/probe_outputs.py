import sys
sys.path.insert(0, "vm-lab")
from guest_console import main

main([
    "which xrandr; grep -i -E 'connected|output [A-Z]+-[0-9]|Virtual-[0-9]|VGA-[0-9]' /var/log/Xorg.0.log | head -10",
])
