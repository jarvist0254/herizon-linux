import sys
sys.path.insert(0, "vm-lab")
from guest_console import main

main([
    "export DISPLAY=:0; IMG=/usr/share/backgrounds/herizon/herizon-wallpaper-official.png; "
    "xfconf-query -c xfce4-desktop -p /backdrop/screen0/monitorVGA-1/workspace0/last-image --create -t string -s $IMG; "
    "xfconf-query -c xfce4-desktop -p /backdrop/screen0/monitorVGA-1/workspace0/image-style --create -t int -s 4; "
    "xfdesktop --reload; echo VGA1-SET",
])
