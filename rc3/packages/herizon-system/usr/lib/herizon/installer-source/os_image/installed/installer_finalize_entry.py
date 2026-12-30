#!/usr/bin/python3 -I
"""Bridge from the Calamares shellprocess to the mutating finalizer.

Runs isolated (python3 -I ignores PYTHON* variables, plain environment
variables are still readable), so the validated role is taken from the
single environment variable owned by the role authority. A missing or
malformed role is refused here, before any delegation to the finalizer and
therefore before the first target write; there is no silent Desktop
fallback.
"""
from pathlib import Path
import os
import sys
sys.path.insert(0, '/usr/lib/herizon')
try:
    from li.sidecar_mode import ENVIRONMENT_VARIABLE, InstallRole
except ImportError:
    from sidecar_mode import ENVIRONMENT_VARIABLE, InstallRole
from installer_finalize import finalize_target

if len(sys.argv) != 2:
    raise SystemExit('A mounted installer target is required')
target = Path(sys.argv[1])
if not target.is_mount():
    raise SystemExit('A mounted installer target is required')
token = os.environ.get(ENVIRONMENT_VARIABLE)
if token is None:
    raise SystemExit('A validated installation role is required')
finalize_target(target, InstallRole.parse(token))
