import sys
sys.path.insert(0, "vm-lab")
from guest_console import main

main([
    "export DISPLAY=:0; xfconf-query -c xfwm4 -p /general/use_compositing -s false; echo COMP-OFF",
])
