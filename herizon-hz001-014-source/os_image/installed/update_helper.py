#!/usr/bin/python3 -I
"""Authenticated, fixed-package APT operations; never bypass repository trust."""
import json
import os
from pathlib import Path
import re
import subprocess
import sys

PACKAGES = ('herizon-runtime', 'herizon-system', 'herizon-development-tools', 'herizon-cybersecurity-tools')


class RecoveryRequiredError(ValueError):
    """The installed fixed Herizon package cohort needs manual recovery."""


class CandidateCohortError(ValueError):
    """The signed repository does not expose one complete package cohort."""


def run(argv):
    return subprocess.run(argv, check=True, capture_output=True, text=True, timeout=1100, env={**os.environ, 'DEBIAN_FRONTEND': 'noninteractive'}).stdout


def installed(package):
    status = run(['/usr/bin/dpkg-query', '-W', '-f=${db:Status-Abbrev}\\t${Version}', package]).strip().split()
    if len(status) != 2 or status[0] != 'ii' or not status[1]:
        raise RecoveryRequiredError
    return status[1]


def installed_cohort():
    try:
        versions = [installed(package) for package in PACKAGES]
    except Exception:
        raise RecoveryRequiredError from None
    if len(set(versions)) != 1:
        raise RecoveryRequiredError
    return versions[0]


def candidate(package):
    policy = run(['/usr/bin/apt-cache', 'policy', package])
    match = re.search(r'^\s*Candidate:\s*(\S+)', policy, re.M)
    if not match or match.group(1) == '(none)':
        raise ValueError('No available package')
    version = match.group(1)
    entries = re.split(r'(?m)^\s+(?:\*\*\*\s+)?(?=\S+\s+\d+\s*$)', policy)
    selected = next((entry for entry in entries if entry.splitlines() and entry.splitlines()[0].split()[0] == version), '')
    origins = re.findall(r'^\s*\d+\s+(https?://\S+)', selected, re.M)
    if not origins or {origin.rstrip('/') for origin in origins} != {'https://jarvist0254.github.io/herizon-linux/apt'}:
        raise ValueError('Candidate is not from the Herizon channel')
    details = run(['/usr/bin/apt-cache', 'show', f'{package}={version}'])
    architecture = re.search(r'^Architecture:\s*(\S+)', details, re.M)
    if not architecture or architecture.group(1) not in {'all', 'amd64'}:
        raise ValueError('Incompatible architecture')
    return version


def candidate_cohort():
    try:
        versions = [candidate(package) for package in PACKAGES]
    except Exception:
        raise CandidateCohortError from None
    if len(set(versions)) != 1:
        raise CandidateCohortError
    return versions[0]


def recovery_required_response():
    return {
        'state': 'RECOVERY_REQUIRED',
        'candidate': None,
        'available': False,
        'message': 'Installed Herizon packages are missing or inconsistent. Recover the signed package cohort before checking for updates.',
    }


def candidate_not_ready_response(installed_version):
    return {
        'state': 'NOT_READY',
        'installed': installed_version,
        'candidate': None,
        'available': False,
        'message': 'The signed Herizon update cohort is incomplete or inconsistent. No update is available.',
    }


def main():
    try:
        import grp
        import pwd
        if os.geteuid() != 0 or len(sys.argv) != 1:
            raise PermissionError('Administrator required')
        uid = os.environ.get('PKEXEC_UID') or os.environ.get('SUDO_UID')
        account = pwd.getpwuid(int(uid))
        if not 1000 <= account.pw_uid < 65534 or grp.getgrnam('sudo').gr_gid not in os.getgrouplist(account.pw_name, account.pw_gid):
            raise PermissionError('Local administrator required')
        raw = sys.stdin.read(1025)
        if len(raw) > 1024:
            raise ValueError('Request too large')
        request = json.loads(raw)
        if not isinstance(request, dict) or set(request) - {'operation', 'version'} or request.get('operation') not in {'check', 'install'}:
            raise ValueError('Unknown operation')
        channel = json.loads(Path('/etc/herizon/update-channel.json').read_text())
        if channel.get('active') is not True or channel.get('url') != 'https://jarvist0254.github.io/herizon-linux/apt/' or not Path('/usr/share/keyrings/herizon-archive-keyring.asc').is_file():
            print(json.dumps({'state': 'NOT_ENABLED', 'message': 'The signed Herizon update channel has not been activated.'}))
            return 0
        sys.path.insert(0, '/opt/herizon')
        from li.update_service import available_update, _version
        trust = ['-o', 'Acquire::AllowInsecureRepositories=false', '-o', 'APT::Get::AllowUnauthenticated=false']
        try:
            old = installed_cohort()
        except RecoveryRequiredError:
            print(json.dumps(recovery_required_response()))
            return 0
        _version(old)
        run(['/usr/bin/apt-get', *trust, 'update', '--error-on=any'])
        if request['operation'] == 'check':
            try:
                new = candidate_cohort()
            except CandidateCohortError:
                print(json.dumps(candidate_not_ready_response(old)))
                return 0
            _version(new)
            print(json.dumps({'state': 'PASS', 'installed': old, 'candidate': new, 'available': available_update(old, new)}))
            return 0
        new = candidate_cohort()
        _version(new)
        if request['operation'] == 'install':
            if request.get('version') != new or not available_update(old, new):
                raise ValueError('Candidate changed or would downgrade')
            run(['/usr/bin/apt-get', *trust, '-o', 'Dpkg::Options::=--force-confold', 'install', '--yes', '--only-upgrade', '--no-install-recommends', *(f'{package}={new}' for package in PACKAGES)])
            if installed_cohort() != new:
                raise ValueError('Installed version check failed')
            old = new
        print(json.dumps({'state': 'PASS', 'installed': old, 'candidate': new, 'available': available_update(old, new)}))
        return 0
    except Exception:
        print(json.dumps({'state': 'FAILED', 'message': 'APT could not verify or finish the Herizon update. Your personal files are retained.'}))
        return 1


if __name__ == '__main__':
    raise SystemExit(main())
