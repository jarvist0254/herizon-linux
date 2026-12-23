"""Passive signed-update notification decisions: snooze, dedup, truthful text and notify-send.

The user-scope timer calls ``main()``. Nothing here accepts a path, URI, key or APT override from
argv, env or a user file; the only runtime input is the XDG state base mandated by C12. Every
outcome other than a verified available cohort produces no notification, and pause covers every
severity including CRITICAL.
"""
import hashlib
import json
import os
import subprocess
import time
from pathlib import Path

from li import update_service


# --- Pause/snooze policy (ED-05) -------------------------------------------------------------
SCHEMA_VERSION = 1
PAUSE_PRESETS = {'1h': 3600, '8h': 28800, '24h': 86400, '7d': 604800, '30d': 2592000}
MAX_PAUSE_SECONDS = 30 * 24 * 3600
STATE_FILE = 'update-check-state.json'
MAX_IDENTITIES = 32

# --- Notification transport (ED-01: image presence is NOT_CHECKED, so absence must degrade) ----
NOTIFY_BINARY = '/usr/bin/notify-send'
NOTIFY_TIMEOUT = 30
NOTIFY_EXPIRE_MS = 15000
TITLE_BASE = 'Herizon update available'
UNCLASSIFIED_LABEL = 'unclassified'


def state_directory(root=None, environ=None):
    """The owner-only state base: ${XDG_STATE_HOME:-$HOME/.local/state}/herizon/update-check."""
    return Path(root) if root is not None else update_service.state_root(environ)


def state_file(root=None, environ=None):
    return state_directory(root, environ) / STATE_FILE


def _fresh():
    return {'schema': SCHEMA_VERSION, 'paused_until': None, 'notified': {}, 'unreadable': False}


def _normalise(raw):
    if not isinstance(raw, dict):
        raise ValueError('state must be an object')
    if raw.get('schema') != SCHEMA_VERSION:
        raise ValueError('unsupported state schema')
    expiry = raw.get('paused_until')
    if expiry is not None and (isinstance(expiry, bool) or not isinstance(expiry, (int, float)) or expiry < 0):
        raise ValueError('invalid pause expiry')
    notified = raw.get('notified', {})
    if not isinstance(notified, dict):
        raise ValueError('invalid notified map')
    clean = {}
    for key, value in notified.items():
        if not isinstance(key, str) or not key or len(key) > 200:
            continue
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            continue
        clean[key] = float(value)
    return {'schema': SCHEMA_VERSION, 'paused_until': expiry, 'notified': clean, 'unreadable': False}


def load_state(path):
    """A missing state file is a clean slate; an unreadable one fails closed as if paused (C5/C7)."""
    path = Path(path)
    if not path.exists():
        return _fresh()
    try:
        return _normalise(json.loads(path.read_text(encoding='utf-8')))
    except (OSError, ValueError, TypeError):
        state = _fresh()
        state['paused_until'] = time.time() + MAX_PAUSE_SECONDS
        state['unreadable'] = True
        return state


def save_state(state, path):
    path = Path(path)
    payload = {'schema': SCHEMA_VERSION, 'paused_until': state.get('paused_until'),
               'notified': {key: float(value) for key, value in (state.get('notified') or {}).items()}}
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        os.chmod(path.parent, 0o700)
        temporary = path.with_name(path.name + '.tmp')
        descriptor = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(descriptor, 'w', encoding='utf-8') as handle:
            handle.write(json.dumps(payload, sort_keys=True))
        os.chmod(temporary, 0o600)
        os.replace(temporary, path)
        os.chmod(path, 0o600)
        return True
    except OSError:
        return False


def pause_seconds(value):
    """Presets by name, or one bounded custom duration in whole seconds (ED-05)."""
    if isinstance(value, str) and value.strip().lower() in PAUSE_PRESETS:
        return PAUSE_PRESETS[value.strip().lower()]
    if isinstance(value, bool):
        raise ValueError('Pause duration must be a positive whole number of seconds')
    if isinstance(value, str):
        text = value.strip()
        if not text.isdigit():
            raise ValueError('Pause duration must be a preset name or whole seconds')
        value = int(text)
    if not isinstance(value, int) or value < 1 or value > MAX_PAUSE_SECONDS:
        raise ValueError('Pause duration is out of range')
    return value


def pause(value, root=None, environ=None, now=None):
    seconds = pause_seconds(value)
    path = state_file(root, environ)
    state = load_state(path)
    state['paused_until'] = (time.time() if now is None else now) + seconds
    state['unreadable'] = False
    return state, save_state(state, path), seconds


def snooze(preset, root=None, environ=None, now=None):
    return pause(preset, root=root, environ=environ, now=now)


def is_paused(state, now=None):
    expiry = state.get('paused_until')
    if expiry is None:
        return False
    return (time.time() if now is None else now) < float(expiry)


def pause_remaining(state, now=None):
    expiry = state.get('paused_until')
    if expiry is None:
        return 0
    return max(0, float(expiry) - (time.time() if now is None else now))


def resume(root=None, environ=None):
    """Clear the pause only, keeping the dedup history. Idempotent (C7)."""
    path = state_file(root, environ)
    state = load_state(path)
    if state.get('paused_until') is None and not state.get('unreadable'):
        return state, True
    state['paused_until'] = None
    state['unreadable'] = False
    return state, save_state(state, path)


def reset(root=None, environ=None):
    """Clear the pause *and* the dedup history. Idempotent."""
    path = state_file(root, environ)
    state = load_state(path)
    state['paused_until'] = None
    state['notified'] = {}
    state['unreadable'] = False
    return state, save_state(state, path)


def _prune(notified):
    if len(notified) <= MAX_IDENTITIES:
        return notified
    return dict(sorted(notified.items(), key=lambda item: item[1])[-MAX_IDENTITIES:])


# --- Dedup identity (ED-06) ------------------------------------------------------------------

def dedup_key(candidate, advisory):
    """Version-only while unclassified; version plus advisory identity once verified."""
    advisory = advisory or {}
    if not advisory.get('classified'):
        return f'{candidate}|{UNCLASSIFIED_LABEL}'
    identifier = advisory.get('identifier')
    if identifier:
        return f'{candidate}|{identifier}'
    block = json.dumps([advisory.get('severity'), advisory.get('category')], sort_keys=True)
    return f'{candidate}|sha256:{hashlib.sha256(block.encode("utf-8")).hexdigest()[:16]}'


def already_notified(state, key):
    return key in (state.get('notified') or {})


# --- Truthful notification text (C6/C9) ------------------------------------------------------

def notification_text(result):
    advisory = result.get('advisory') or {}
    if advisory.get('classified'):
        details = [str(advisory[key]) for key in ('severity', 'category', 'identifier') if advisory.get(key)]
        advisory_line = 'Advisory: ' + ' / '.join(details) + '.'
        title = f'Herizon {str(advisory["severity"]).lower()} update available' if advisory.get('severity') else TITLE_BASE
    else:
        advisory_line = f'Advisory: {UNCLASSIFIED_LABEL}.'
        title = TITLE_BASE
    body = (f"Herizon {result.get('candidate')} is available from the signed Herizon channel. {advisory_line} "
            'Open Herizon Updates to review it and install it yourself - nothing is installed automatically.')
    return title, body


def send_notification(title, body, invoke=subprocess.run):
    """Fire the desktop notification, degrading non-fatally when the binary or session is absent."""
    argv = [NOTIFY_BINARY, f'--expire-time={NOTIFY_EXPIRE_MS}', '--', title, body]
    try:
        completed = invoke(argv, capture_output=True, text=True, timeout=NOTIFY_TIMEOUT)
    except OSError:
        return {'delivered': False, 'reason': 'notifier-unavailable', 'argv': argv}
    except (subprocess.SubprocessError, ValueError):
        return {'delivered': False, 'reason': 'notifier-failed', 'argv': argv}
    if getattr(completed, 'returncode', 1) != 0:
        return {'delivered': False, 'reason': 'notifier-rejected', 'argv': argv}
    return {'delivered': True, 'reason': 'delivered', 'argv': argv}


# --- Decision core ---------------------------------------------------------------------------

def decide(result, state, now=None):
    """One action: notify, or stay silent with a recorded reason. Fail-closed by construction."""
    moment = time.time() if now is None else now
    if result.get('state') != 'PASS' or result.get('available') is not True:
        return {'action': 'no-notification', 'reason': f"unavailable:{result.get('state')}",
                'title': None, 'body': None, 'key': None}
    if is_paused(state, moment):
        return {'action': 'suppress-paused',
                'reason': 'state-unreadable' if state.get('unreadable') else 'paused',
                'title': None, 'body': None, 'key': None}
    title, body = notification_text(result)
    key = dedup_key(result.get('candidate'), result.get('advisory'))
    if already_notified(state, key):
        return {'action': 'suppress-duplicate', 'reason': 'already-notified', 'title': title, 'body': body, 'key': key}
    return {'action': 'notify', 'reason': 'new-available-update', 'title': title, 'body': body, 'key': key}


def run_check(invoke=subprocess.run, environ=None, root=None, probe=None, notifier=None, clock=time.time):
    """Refresh, decide, notify at most once per identity, then persist owner-only state."""
    base = state_directory(root, environ)
    refreshed = update_service.refresh_availability(invoke=invoke, environ=environ, root=base / 'apt',
                                                   probe=probe or update_service._probe_file)
    path = base / STATE_FILE
    state = load_state(path)
    now = clock()
    decision = decide(refreshed, state, now)
    receipt = {'state': refreshed.get('state'), 'available': refreshed.get('available'),
               'candidate': refreshed.get('candidate'), 'advisory': refreshed.get('advisory'),
               'action': decision['action'], 'reason': decision['reason'], 'delivered': False, 'saved': True}
    if decision['action'] != 'notify':
        return receipt
    deliver = notifier or (lambda title, text: send_notification(title, text, invoke=invoke))
    outcome = deliver(decision['title'], decision['body'])
    receipt['delivered'] = bool(outcome.get('delivered'))
    receipt['notify_reason'] = outcome.get('reason')
    if receipt['delivered']:
        state['notified'] = _prune({**(state.get('notified') or {}), decision['key']: float(now)})
        receipt['saved'] = save_state(state, path)
    return receipt


def main():
    """Timer entry point. Every degraded outcome is non-fatal (C12), so this returns 0."""
    try:
        run_check()
    except Exception:
        return 0
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
