"""Herizon OS — HZ-049 VM boot lab and HZ-052 hardware qualification helpers.

Qwen lane (owner: vm-lab agent).  stdlib only; Python 3.10 and 3.12.

Sub-modules
-----------
``vbox``      thin, injected VBoxManage wrapper (command builders + guards)
``lab``       HZ-049 orchestration: ISO pin/verify, disposable VM, boot attempt
``hardware``  HZ-052 qualification passport over observable host hardware

Everything here is deliberately offline-testable: the builders and guards are
pure functions, and every side effect goes through an injected runner so the
durable test file (``tests/hz/test_vmlab.py``) passes with VirtualBox absent.
"""
from __future__ import annotations

from enum import Enum


class Verdict(str, Enum):
    """Evidence-graded verdict for one qualification row.

    ``NOT_CHECKED`` is a first-class outcome: an unobserved check never
    renders as ``PASS`` and never blocks the record from being written
    (HZ-049/HZ-052 negative control: absence of evidence is evidence of
    absence, not success).
    """

    PASS = "PASS"
    PARTIAL = "PARTIAL"
    FAIL = "FAIL"
    NOT_CHECKED = "NOT_CHECKED"


__all__ = ["Verdict"]
