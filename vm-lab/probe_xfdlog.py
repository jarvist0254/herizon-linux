import sys
sys.path.insert(0, "vm-lab")
from guest_console import main

main([
    "export DISPLAY=:0; pkill -x xfdesktop; sleep 3; G_MESSAGES_DEBUG=all xfdesktop > /tmp/xfd2.log 2>&1 & sleep 12; echo XFD-UP; wc -l /tmp/xfd2.log",
])
