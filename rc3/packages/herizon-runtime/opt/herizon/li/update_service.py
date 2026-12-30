"""Explicit signed-APT update checks, Debian version ordering and the passive availability refresh.

``refresh_availability`` is the unprivileged path used by the user-scope timer. It never reaches
``request_update`` and therefore never the ``sudo``/``pkexec`` calls in it, it never writes
root-owned APT state, and every source, key and ``Dir::*`` value is a module constant. Only a
signature-verified, complete, same-version cohort from the pinned channel is reported available.
"""
import json
import os
import re
import subprocess
import time
from pathlib import Path
from li import update_internal_channel as internal_channel


# --- Pinned channel identity (C4). None of these may be supplied by argv, env, a desktop Exec
# --- line or a user file; the only runtime input is the XDG state base mandated by C12.
HERIZON_CHANNEL = 'https://jehorizon.com/herizon-linux/apt/'
HERIZON_KEYRING = '/usr/share/keyrings/herizon-archive-keyring.asc'
HERIZON_CHANNEL_STATE = '/etc/herizon/update-channel.json'
HERIZON_DPKG_STATUS = '/var/lib/dpkg/status'
HERIZON_COHORT = ('herizon-runtime', 'herizon-system', 'herizon-development-tools', 'herizon-cybersecurity-tools')
HERIZON_SUITE = 'trixie'
HERIZON_COMPONENTS = ('main',)
HERIZON_ARCHITECTURE = 'amd64'
HERIZON_COMPATIBLE_ARCHITECTURES = ('amd64', 'all')
APT_GET = '/usr/bin/apt-get'
APT_CACHE = '/usr/bin/apt-cache'
APT_TIMEOUT = 600
# Check-Valid-Until and a pinned architecture list strengthen the two pre-existing trust options.
APT_TRUST = (
    'Acquire::AllowInsecureRepositories=false',
    'APT::Get::AllowUnauthenticated=false',
    'Acquire::Check-Valid-Until=true',
    'APT::Architectures=amd64',
)
# Advisory metadata is optional and post-verification only (C9 / ED-03): allow-listed names and
# values, everything else is unclassified and claims nothing.
ADVISORY_SEVERITY_KEYS = ('Herizon-Advisory-Sev', 'Herizon-Advisory-Severity', 'Severity')
ADVISORY_CATEGORY_KEYS = ('Herizon-Advisory-Category', 'Category')
ADVISORY_IDENTIFIER_KEYS = ('Herizon-Advisory-ID', 'Advisory-ID', 'Herizon-Advisory-Id')
# Exactly the four publishable levels. MEDIUM is deliberately absent: a publisher that writes it is
# read as unclassified rather than handed a severity this allow-list never granted. RECOMMENDED is
# present so a recommended-but-not-critical advisory can name itself truthfully.
ADVISORY_SEVERITIES = ('LOW', 'RECOMMENDED', 'HIGH', 'CRITICAL')
ADVISORY_CATEGORIES = ('SECURITY', 'STABILITY', 'FEATURES', 'RANGE')
ADVISORY_IDENTIFIER = re.compile(r'[A-Za-z0-9][A-Za-z0-9._:/+-]{0,79}\Z')
UNCERTIFIED = {'classified': False, 'label': 'unclassified', 'severity': None, 'category': None, 'identifier': None}

OFFLINE_MARKERS = ('could not connect', 'connection refused', 'temporary failure', 'could not resolve',
                   'failed to fetch', 'network is unreachable', 'no route to host', 'unable to connect',
                   'is not reachable', 'could not open a connection')
UNTRUSTED_MARKERS = ('not signed', 'signatures couldn', "couldn't be verified", 'couldn’t be verified',
                     'no_pubkey', 'badsig', 'bad signature', 'invalid signature', 'hash sum mismatch',
                     'size hashsum mismatch', 'is expired', 'valid until failed', 'valid-until',
                     'released before', 'has expired', 'not authenticated', 'unsigned')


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
    # ED-C1 option (a): the helper keeps exit 1 for a refusal, because that is the code sudo, pkexec
    # and any automation already key on. A structured REFUSED is the helper's own diagnosis of a
    # request it never acted on, so it survives to the updates window; every other state from a
    # failed exit is still rewritten to FAILED and cannot keep claiming availability (IC-6).
    if result.returncode != 0 and response.get('state') != 'REFUSED':
        response['state'] = 'FAILED'
        response['available'] = False
    return response


# --- Passive availability refresh -----------------------------------------------------------

class RefreshRefused(Exception):
    """A fail-closed refresh outcome carrying the state the notifier must report."""

    def __init__(self, state, message):
        super().__init__(message)
        self.state, self.message = state, message


def _result(state, message, installed=None, candidate=None, available=False, advisory=None):
    return {
        'state': state,
        'available': bool(available) and state == 'PASS',
        'installed': installed,
        'candidate': candidate if state in ('PASS', 'UP_TO_DATE') else None,
        'advisory': dict(UNCERTIFIED if advisory is None else advisory),
        'message': message,
    }


def state_root(environ=None):
    """Owner-only user state base (C12): ${XDG_STATE_HOME:-$HOME/.local/state}/herizon/update-check.

    A caller-supplied `environ` is read for its own ``HOME``: ``Path.home()`` resolves the *process*
    home, so an injected environment that carries only ``HOME`` would otherwise be ignored and the
    refresh would write outside the account it was asked to use. ``XDG_STATE_HOME`` still wins, and
    the process home stays the fallback for an environment that names neither."""
    env = os.environ if environ is None else environ
    base = (env.get('XDG_STATE_HOME') or '').strip()
    if not base:
        home = (env.get('HOME') or '').strip()
        base = str(Path(home) / '.local' / 'state') if home else str(Path.home() / '.local' / 'state')
    return Path(base) / 'herizon' / 'update-check'


def apt_root(root=None, environ=None):
    return Path(root) if root is not None else state_root(environ) / 'apt'


def directory_options(root):
    """Every APT path is pinned under the private root. ``Dir`` itself is deliberately left alone so
    ``Dir::Bin::Methods`` still resolves; relative defaults then inherit the private parents."""
    root = Path(root)
    state, cache, etc, log = root / 'state', root / 'cache', root / 'etc', root / 'log'
    return {
        'dirs': {
            'Dir::State': state,
            'Dir::State::lists': state / 'lists',
            'Dir::Cache': cache,
            'Dir::Cache::archives': cache / 'archives',
            'Dir::Etc': etc,
            'Dir::Etc::parts': etc / 'apt.conf.d',
            'Dir::Etc::sourceparts': etc / 'sources.list.d',
            'Dir::Etc::preferencesparts': etc / 'preferences.d',
            'Dir::Etc::trustedparts': etc / 'trusted.gpg.d',
            'Dir::Log': log,
        },
        'files': {
            'Dir::State::status': state / 'status',
            'Dir::Cache::pkgcache': cache / 'pkgcache.bin',
            'Dir::Cache::srcpkgcache': cache / 'src-pkgcache.bin',
            'Dir::Etc::main': etc / 'apt.conf',
            'Dir::Etc::sourcelist': etc / 'sources.list',
            'Dir::Etc::preferences': etc / 'preferences',
            'Dir::Etc::netrc': etc / 'netrc',
            'Dir::Etc::trusted': etc / 'trusted.gpg',
        },
    }


def directory_argv(root):
    argv = []
    options = directory_options(root)
    for group in ('dirs', 'files'):
        for key, value in options[group].items():
            argv += ['-o', f'{key}={Path(value)}']
    return argv


def trust_argv():
    argv = []
    for option in APT_TRUST:
        argv += ['-o', option]
    return argv


SCRUBBED_ENV_KEYS = frozenset({'APT_CONFIG', 'SOURCE_DATE_EPOCH', 'DEBIAN_FRONTEND', 'HTTP_PROXY',
                               'HTTPS_PROXY', 'FTP_PROXY', 'ALL_PROXY', 'NO_PROXY'})


def apt_environment(environ=None):
    """Drop every environment surface that could redirect APT config, trust or the mirror (C4)."""
    env = dict(os.environ if environ is None else environ)
    for key in list(env):
        upper = key.upper()
        if upper in SCRUBBED_ENV_KEYS or upper.startswith('APT_') or upper.endswith('_PROXY'):
            del env[key]
    env['DEBIAN_FRONTEND'] = 'noninteractive'
    env['LC_ALL'] = 'C'
    return env


def pinned_sources(channel=HERIZON_CHANNEL):
    if channel not in (HERIZON_CHANNEL, internal_channel.INTERNAL_CHANNEL):
        raise ValueError('Unknown Herizon channel')
    return 'deb [arch={} signed-by={} lang=none] {} {} {}\n'.format(
        HERIZON_ARCHITECTURE, HERIZON_KEYRING, channel, HERIZON_SUITE, ' '.join(HERIZON_COMPONENTS))


def _probe_file(path):
    try:
        path = Path(path)
        if not path.is_file():
            return {'exists': False, 'text': None}
        return {'exists': True, 'text': path.read_text(encoding='utf-8', errors='replace')}
    except OSError:
        return {'exists': False, 'text': None}


def channel_ready(probe=_probe_file, *, channel=HERIZON_CHANNEL):
    """The pinned keyring must exist and the activation record must agree with the pinned URI. A
    missing, unreadable or disagreeing record fails closed."""
    expected_channel = channel
    if expected_channel not in (HERIZON_CHANNEL, internal_channel.INTERNAL_CHANNEL):
        return False
    if not probe(HERIZON_KEYRING)['exists']:
        return False
    try:
        channel = json.loads(probe(HERIZON_CHANNEL_STATE)['text'])
    except (TypeError, ValueError):
        return False
    return isinstance(channel, dict) and channel.get('active') is True and channel.get('url') == expected_channel


def prepare_private_tree(root, probe=_probe_file, *, channel=HERIZON_CHANNEL):
    """Create the owner-only private tree and return the copied dpkg status text."""
    root = Path(root)
    options = directory_options(root)
    for value in options['dirs'].values():
        Path(value).mkdir(parents=True, exist_ok=True)
        os.chmod(Path(value), 0o700)
    status = probe(HERIZON_DPKG_STATUS)['text']
    if status is None:
        raise RefreshRefused('RECOVERY_REQUIRED', 'The installed package database could not be read.')
    contents = {'Dir::State::status': status, 'Dir::Etc::sourcelist': pinned_sources(channel)}
    for key, value in options['files'].items():
        path = Path(value)
        path.parent.mkdir(parents=True, exist_ok=True)
        temporary = path.with_name(path.name + '.tmp')
        temporary.write_text(contents.get(key, ''), encoding='utf-8')
        os.chmod(temporary, 0o600)
        os.replace(temporary, path)
        os.chmod(path, 0o600)
    return status


def stanza_fields(text):
    records = []
    for block in re.split(r'\n[ \t]*\n', str(text or '')):
        if not block.strip():
            continue
        fields = {}
        for line in block.splitlines():
            match = re.fullmatch(r'([A-Za-z0-9][A-Za-z0-9-]*):[ \t]*(.*)', line)
            if match:
                fields.setdefault(match.group(1), []).append(match.group(2).strip())
        records.append(fields)
    return records


def _values(record, names):
    collected = []
    for name in names:
        collected += record.get(name, [])
    return collected


def installed_cohort(status_text):
    versions = {}
    for record in stanza_fields(status_text):
        names = record.get('Package', [])
        if not names or names[-1] not in HERIZON_COHORT:
            continue
        status = (record.get('Status') or [''])[-1]
        version = (record.get('Version') or [''])[-1]
        if status != 'install ok installed' or not version:
            raise RefreshRefused('RECOVERY_REQUIRED', 'Installed Herizon packages are missing or inconsistent.')
        versions[names[-1]] = version
    if len(versions) != len(HERIZON_COHORT) or len(set(versions.values())) != 1:
        raise RefreshRefused('RECOVERY_REQUIRED', 'Installed Herizon packages are missing or inconsistent.')
    installed = next(iter(versions.values()))
    try:
        _version(installed)
    except ValueError:
        raise RefreshRefused('RECOVERY_REQUIRED', 'Installed Herizon version is not a Debian version.') from None
    return installed


def policy_candidate(package, text, *, channel=HERIZON_CHANNEL):
    match = re.search(r'^\s*Candidate:\s*(\S+)', text, re.M)
    if not match or match.group(1) == '(none)':
        raise RefreshRefused('NOT_READY', 'No signed candidate package is listed.')
    version = match.group(1)
    entries = re.split(r'(?m)^\s+(?:\*\*\*\s+)?(?=\S+\s+\d+\s*$)', text)
    selected = next((entry for entry in entries if entry.splitlines() and entry.splitlines()[0].split()[0] == version), '')
    origins = {origin.rstrip('/') for origin in re.findall(r'^\s*\d+\s+(\S+)\s+[^\n]*\bPackages\s*$', selected, re.M)}
    if channel not in (HERIZON_CHANNEL, internal_channel.INTERNAL_CHANNEL) or origins != {channel.rstrip('/')} or not origins:
        raise RefreshRefused('UNTRUSTED', 'Candidate is not from the pinned Herizon channel.')
    return version


def show_architecture(text):
    for record in stanza_fields(text):
        architecture = (record.get('Architecture') or [''])[-1]
        if not architecture:
            continue
        if architecture not in HERIZON_COMPATIBLE_ARCHITECTURES:
            raise RefreshRefused('NOT_READY', 'Candidate architecture is not compatible.')
        return architecture
    raise RefreshRefused('NOT_READY', 'Candidate architecture is unknown.')


def candidate_cohort(policy_reader, show_reader, *, channel=HERIZON_CHANNEL):
    versions = [policy_candidate(package, policy_reader(package), channel=channel) for package in HERIZON_COHORT]
    if len(set(versions)) != 1:
        raise RefreshRefused('NOT_READY', 'The signed Herizon update cohort is incomplete or inconsistent.')
    candidate = versions[0]
    for package in HERIZON_COHORT:
        show_architecture(show_reader(package, candidate))
    try:
        _version(candidate)
    except ValueError:
        raise RefreshRefused('UNTRUSTED', 'Candidate version is not a Debian version.') from None
    return candidate


def advisory_from_records(text):
    """Allow-listed, post-verification advisory parse (C9). Absent metadata is unclassified;
    unknown, malformed or conflicting metadata claims nothing and never blocks the update."""
    severities, categories, identifiers, present = [], [], [], False
    for record in stanza_fields(text):
        found = _values(record, ADVISORY_SEVERITY_KEYS) + _values(record, ADVISORY_CATEGORY_KEYS) + _values(record, ADVISORY_IDENTIFIER_KEYS)
        present = present or bool(found)
        severities += _values(record, ADVISORY_SEVERITY_KEYS)
        categories += _values(record, ADVISORY_CATEGORY_KEYS)
        identifiers += _values(record, ADVISORY_IDENTIFIER_KEYS)
    if not present:
        return dict(UNCERTIFIED)
    if len(set(severities)) > 1 or len(set(categories)) > 1 or len(set(identifiers)) > 1:
        return dict(UNCERTIFIED)
    severity = severities[0].upper() if severities else None
    category = categories[0].upper() if categories else None
    identifier = identifiers[0] if identifiers else None
    if severity is not None and severity not in ADVISORY_SEVERITIES:
        return dict(UNCERTIFIED)
    if category is not None and category not in ADVISORY_CATEGORIES:
        return dict(UNCERTIFIED)
    if identifier is not None and not ADVISORY_IDENTIFIER.match(identifier):
        return dict(UNCERTIFIED)
    if severity is category is identifier is None:
        return dict(UNCERTIFIED)
    return {
        'classified': True,
        'label': (severity or 'unclassified').lower(),
        'severity': severity,
        'category': category,
        'identifier': identifier,
    }


def classify_failure(returncode, stderr):
    """Labels a non-zero refresh outcome. Every non-zero outcome fails closed regardless of which
    label is chosen; the label only names the state the notifier reports."""
    text = str(stderr or '').lower()
    if returncode == 0:
        return None
    if any(marker in text for marker in UNTRUSTED_MARKERS):
        return 'UNTRUSTED', 'The signed Herizon index could not be verified. No update is offered.'
    if any(marker in text for marker in OFFLINE_MARKERS):
        return 'OFFLINE', 'Herizon could not reach the signed update channel. No update is offered.'
    return 'UNAVAILABLE', 'The Herizon update index is unavailable. No update is offered.'


def refresh_availability(invoke=subprocess.run, environ=None, root=None, probe=_probe_file):
    """Unprivileged passive availability refresh (C3/C4/C5): never privileged, never installing."""
    base = Path(root) if root is not None else apt_root(environ=environ)
    try:
        profile = internal_channel.load_profile()
        channel = profile.channel if profile is not None else HERIZON_CHANNEL
        if not channel_ready(probe, channel=channel):
            return _result('NOT_ENABLED', 'The signed Herizon update channel has not been activated.')
        status_text = prepare_private_tree(base, probe=probe, channel=channel)
        options = directory_argv(base) + trust_argv()
        updated = invoke([APT_GET, *options, 'update', '--error-on=any'], capture_output=True, text=True,
                         timeout=APT_TIMEOUT, env=apt_environment(environ))
        failure = classify_failure(getattr(updated, 'returncode', 1), getattr(updated, 'stderr', ''))
        if failure:
            return _result(*failure)
        installed = installed_cohort(status_text)

        def policy_reader(package):
            result = invoke([APT_CACHE, *options, 'policy', package], capture_output=True, text=True,
                            timeout=APT_TIMEOUT, env=apt_environment(environ))
            if getattr(result, 'returncode', 1) != 0:
                raise RefreshRefused('UNAVAILABLE', 'The signed candidate list could not be read.')
            return result.stdout or ''

        def show_reader(package, version):
            result = invoke([APT_CACHE, *options, 'show', f'{package}={version}'], capture_output=True, text=True,
                            timeout=APT_TIMEOUT, env=apt_environment(environ))
            if getattr(result, 'returncode', 1) != 0:
                raise RefreshRefused('UNAVAILABLE', 'The signed candidate metadata could not be read.')
            return result.stdout or ''

        candidate = candidate_cohort(policy_reader, show_reader, channel=channel)
        if profile is not None:
            internal_channel.verify_unchanged(profile)
            if candidate != profile.version:
                raise RefreshRefused('UNTRUSTED', 'Candidate differs from the pinned internal cohort.')
        advisory = advisory_from_records(show_reader(HERIZON_COHORT[0], candidate))
        if not available_update(installed, candidate):
            return _result('UP_TO_DATE', 'Herizon is up to date.', installed=installed, candidate=candidate, advisory=advisory)
        return _result('PASS', f'Herizon {candidate} is available.', installed=installed, candidate=candidate,
                       available=True, advisory=advisory)
    except RefreshRefused as refused:
        return _result(refused.state, refused.message)
    except (OSError, ValueError, subprocess.SubprocessError):
        return _result('UNAVAILABLE', 'The Herizon update index is unavailable. No update is offered.')
