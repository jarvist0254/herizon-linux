#!/usr/bin/python3 -I
"""Root-owned pkexec/sudo entry point; input is size bounded and never logged."""
import json
import os
from pathlib import Path
import sys


def main():
    try:
        import grp
        import pwd
        if os.geteuid() != 0 or len(sys.argv) != 1:
            raise PermissionError('Administrator authentication required')
        uid_text = os.environ.get('PKEXEC_UID') or os.environ.get('SUDO_UID')
        if not uid_text or not uid_text.isdecimal():
            raise PermissionError('Authenticated local caller required')
        account = pwd.getpwuid(int(uid_text))
        if not 1000 <= account.pw_uid < 65534 or grp.getgrnam('sudo').gr_gid not in os.getgrouplist(account.pw_name, account.pw_gid):
            raise PermissionError('Local administrator account required')
        payload = sys.stdin.read(8193)
        if len(payload) > 8192:
            raise ValueError('Setup request too large')
        sys.path.insert(0, '/opt/herizon')
        from li.onboarding_policy import validate_account_request, apply_account_request
        result = apply_account_request(validate_account_request(json.loads(payload), account.pw_name))
        print(json.dumps({'state': 'PASS', 'username': result['username']}))
        return 0
    except Exception:
        print(json.dumps({'state': 'FAILED', 'message': 'Setup could not finish. Retry with your current account password.'}))
        return 1


if __name__ == '__main__':
    raise SystemExit(main())
