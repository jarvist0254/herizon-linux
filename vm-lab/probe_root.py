import sys
sys.path.insert(0, "vm-lab")
from guest_console import main

main([
    "export DISPLAY=:0; xfdesktop --quit; sleep 2; xsetroot -solid red; echo ROOT-RED",
])
