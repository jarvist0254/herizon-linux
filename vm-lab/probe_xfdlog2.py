import sys
sys.path.insert(0, "vm-lab")
from guest_console import main

main([
    "wc -l /tmp/xfd2.log; grep -v -E 'AT-SPI|a11y|SessionManager|session manager|Thumbnailer' /tmp/xfd2.log | head -40; echo LOG-DONE",
])
