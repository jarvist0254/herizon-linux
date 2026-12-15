import sys
sys.path.insert(0, "vm-lab")
from guest_console import main

main([
    "export DISPLAY=:0; thunar /home/herizon 2>&1 | head -15; echo THUNAR-EXIT",
])
