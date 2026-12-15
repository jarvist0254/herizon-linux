import sys
sys.path.insert(0, "vm-lab")
from guest_console import main

main([
    "export DISPLAY=:0; xfdesktop & sleep 8; ps aux | grep -c [x]fdesktop; xfconf-query -c xfce4-desktop -p /backdrop/screen0/monitor0/workspace0/last-image; echo XFD-BACK",
])
