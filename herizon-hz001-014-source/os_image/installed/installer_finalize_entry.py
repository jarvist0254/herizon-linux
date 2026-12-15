#!/usr/bin/python3 -I
from pathlib import Path
import sys
sys.path.insert(0, '/usr/lib/herizon')
from installer_finalize import finalize_target
if len(sys.argv) != 2 or not Path(sys.argv[1]).is_mount():
    raise SystemExit('A mounted installer target is required')
finalize_target(Path(sys.argv[1]))
