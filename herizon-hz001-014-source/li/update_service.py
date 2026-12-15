"""Explicit signed-APT update checks and Debian version ordering."""
import json
import re
import subprocess


def _version(value):
    if not isinstance(value, str) or not re.fullmatch(r'(?:[0-9]+:)?[0-9][A-Za-z0-9.+~:-]*', value):
        raise ValueError('Invalid Debian package version')
    epoch, rest = value.split(':', 1) if ':' in value else ('0', value)
    upstream, revision = rest.rsplit('-', 1) if '-' in rest else (rest, '0')
    if not upstream or not re.fullmatch(r'[A-Za-z0-9.+~]+', revision):
        raise ValueError('Invalid Debian revision')
    return int(epoch), upstream, revision


def _part(left, right):
    def order(char):
        return -1 if char == '~' else 0 if not char else ord(char) if char.isalpha() else ord(char) + 256
    while left or right:
        while (left and not left[0].isdigit()) or (right and not right[0].isdigit()):
            a = left[0] if left and not left[0].isdigit() else ''
            b = right[0] if right and not right[0].isdigit() else ''
            if order(a) != order(b):
                return 1 if order(a) > order(b) else -1
            if a: left = left[1:]
            if b: right = right[1:]
        a = re.match(r'[0-9]*', left).group()
        b = re.match(r'[0-9]*', right).group()
        left, right = left[len(a):], right[len(b):]
        a, b = a.lstrip('0'), b.lstrip('0')
        if len(a) != len(b):
            return 1 if len(a) > len(b) else -1
        if a != b:
            return 1 if a > b else -1
    return 0


def available_update(installed: str, candidate: str) -> bool:
    old_epoch, old_upstream, old_revision = _version(installed)
    epoch, upstream, revision = _version(candidate)
    if epoch != old_epoch:
        return epoch > old_epoch
    return (_part(upstream, old_upstream) or _part(revision, old_revision)) > 0


def validate_candidate(installed, candidate, architecture):
    if architecture not in {'amd64', 'all'} or not available_update(installed, candidate):
        raise ValueError('Compatible newer Herizon package required')


def request_update(operation, version=None):
    if operation not in {'check', 'install'}:
        raise ValueError('Unknown update operation')
    request = {'operation': operation}
    if operation == 'install':
        _version(version)
        request['version'] = version
    helper = '/usr/lib/herizon/update-helper'
    payload = json.dumps(request)
    result = subprocess.run(['/usr/bin/sudo', '-n', '--', helper], input=payload, capture_output=True, text=True, timeout=1200)
    if result.returncode != 0 and not result.stdout.strip():
        result = subprocess.run(['/usr/bin/pkexec', helper], input=payload, capture_output=True, text=True, timeout=1200)
    try:
        response = json.loads(result.stdout)
    except ValueError:
        return {'state': 'FAILED', 'message': 'Update authentication or package operation did not finish.'}
    if result.returncode != 0:
        response['state'] = 'FAILED'
    return response
