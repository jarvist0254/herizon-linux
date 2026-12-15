"""Standalone, read-only entrypoint for the exact native host resource collector."""
from __future__ import annotations

import json
import os
from pathlib import Path

from host_resource import collect_host_resource

def _report_path() -> Path:
    return Path(__file__).resolve().parent / "HOST_RESOURCE_READONLY_PROBE.json"


def main() -> int:
    report_path = _report_path()
    try:
        receipt = collect_host_resource()
        report = {
            "schema": "herizon.hz01.native-host-resource-probe/v1",
            "status": "NATIVE_HOST_RESOURCE_READONLY",
            "receipt": receipt,
            "report_path": str(report_path),
            "writes_outside_scope": False,
            "namespace_or_cli_execution": False,
        }
        exit_code = 0
    except Exception as exc:
        report = {
            "schema": "herizon.hz01.native-host-resource-probe/v1",
            "status": "FAILED_OR_UNAVAILABLE",
            "reason": f"{type(exc).__name__}: {exc}",
            "report_path": str(report_path),
            "writes_outside_scope": False,
            "namespace_or_cli_execution": False,
        }
        exit_code = 1
    data = (json.dumps(report, sort_keys=True, indent=2) + "\n").encode("utf-8")
    fd = os.open(report_path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    try:
        view = memoryview(data)
        while view:
            written = os.write(fd, view)
            if written <= 0:
                raise OSError("short evidence write")
            view = view[written:]
        os.fsync(fd)
    finally:
        os.close(fd)
    print(json.dumps(report, sort_keys=True))
    return exit_code


if __name__ == "__main__":
    raise SystemExit(main())
