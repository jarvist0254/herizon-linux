"""Typed, single-use review of the existing assistance service's desktop actions.

Do not interpret model output here. The owner passes only user turns. The NOCA
controller remains in its own sandbox and does not observe the user's desktop.
"""
import os
from pathlib import Path
import re
import secrets
import sys
import threading
import time
from datetime import datetime, timezone

from li.assistance_search import decode_proposal
from li.os_assistance_protocol import ProtocolError


_NOCA = {
    'editor': ('inspect the text editor with noca', 'inspect mousepad with noca', 'noca editor'),
    'capabilities': ('noca', 'what is noca', 'what is nvidia noca', 'nvidia noca',
                     'what can noca do', 'tell me about noca', 'what noca capabilities are available',
                     'noca capabilities', 'show noca capabilities', 'list noca capabilities'),
    'status': ('noca status', 'show noca status', 'check noca status', 'tell me noca status',
               'is noca installed', 'is noca available', 'is noca running', 'check noca'),
    'diagnostics': ('noca diagnostics', 'show noca diagnostics', 'run noca diagnostics'),
    'test': ('noca test', 'test noca', 'run the supported noca test workload',
             'run noca test', 'run a noca test', 'run the noca test'),
    'cancel': ('stop noca', 'cancel noca', 'stop the noca test', 'cancel the noca test',
               'stop noca test', 'noca stop', 'noca cancel', 'stop the current noca operation'),
}
_APPS = {'mousepad':'editor', 'editor':'editor', 'text editor':'editor',
         'calculator':'calculator'}


def route(text):
    """Map a complete user request to a command. Never generate approval."""
    if not isinstance(text, str) or not text.isprintable():
        return None
    value = ' '.join(text.casefold().strip().rstrip('.?!').split())
    if value.startswith('/'):
        return '/noca cancel' if value == '/noca stop' else None
    value = re.sub(r'^(?:(?:can|could|would) you )?(?:please )?', '', value)
    value = value.removesuffix(' please')
    if re.search(r'\bnoca\b', value):
        for op, requests in _NOCA.items():
            if value in requests:
                return '/noca ' + op
        return '/desktop unsupported'
    # Keep courtesy words out of the target, without loosening NOCA dispatch.
    value = re.sub(r'^please, ', '', value.replace('\u2019', "'"))
    value = re.sub(r',? please$', '', value.rstrip(','))
    value = value.removesuffix(' for me')
    value = re.sub(r"^((?:tell me )?what)'s ", r'\1 is ', value)
    if re.fullmatch(
        r'(?:(?:tell me )?what (?:is|do you see|can you see) on (?:my|the) (?:screen|desktop)'
        r'|see my (?:screen|desktop)|describe (?:my screen|what is on my screen))(?: right now)?', value
    ):
        return '/desktop screen'
    if re.fullmatch(
        r'(?:(?:how (?:do|can) i |where can i )(?:see|view|browse|access|find|open|locate) my files'
        r'|where are my files|show (?:me )?my files'
        r'|how (?:do|can) i (?:open|start|launch) (?:the )?(?:file manager|thunar))', value
    ):
        return '/desktop files'
    if re.fullmatch(
        r"(?:do not|don't|not|never) (?:launch|open|start) (?:(?:the|a|my) )?(?:text editor|editor|mousepad)", value
    ):
        return '/desktop cancel'
    if value in ('desktop status', 'desktop capabilities', 'what desktop actions are available',
                 'what can you do on my desktop'):
        return '/desktop status'
    if value in ('cancel desktop action','cancel desktop launch','cancel the desktop action'):
        return '/desktop cancel'
    if re.fullmatch(
        r'(?:(?:what|which) (?:app|application|window) is (?:active|in focus|focused|in the foreground)'
        r'|(?:show|identify|check|tell me|what is|which is) (?:me )?(?:(?:the|my) )?'
        r'(?:active|current|focused|foreground) (?:app|application|window)'
        r'|(?:active|current) window|what (?:app|window) am i using)(?: right now)?', value
    ):
        return '/desktop active'
    launch = re.fullmatch(r'(?:open|start|launch) (?:(?:the|a|my) )?(.+)', value)
    if launch:
        app = launch.group(1)
        if app in _APPS:
            return '/desktop ' + _APPS[app]
        if re.match(r'(?:text editor|mousepad|editor|calculator)\b', app):
            return '/desktop unsupported'
    return None


def _local_display():
    display = os.environ.get('DISPLAY', '')
    if (sys.platform != 'linux' or os.geteuid() == 0 or
            os.environ.get('XDG_SESSION_TYPE', 'x11') not in ('x11','unspecified') or
            not re.fullmatch(r':\d+(?:\.\d+)?', display)):
        raise PermissionError('Use a local X11 desktop as the signed-in user.')
    return display


def _windows():
    from li.assistance_apps import _enumerate_x11_windows
    return _enumerate_x11_windows()


def _process_name(pid):
    process = Path('/proc') / str(pid)
    if process.stat().st_uid != os.getuid():
        raise PermissionError('The active process belongs to a different user.')
    name = (process / 'exe').resolve(strict=True).name
    if not re.fullmatch(r'[A-Za-z0-9._+-]{1,128}', name):
        raise ValueError('Unrecognized executable name.')
    return name


def _result(state, answer, **facts):
    return dict(ok=state in ('review','observed','cancelled','available'),
                state=state, answer=answer, backend='herizon_desktop', **facts)


def _window_evidence(pid, window):
    return (type(pid) is int and 0 < pid < 2**31 and type(window) is str and
            re.fullmatch(r'0x[1-9a-f][0-9a-f]{0,7}', window))


def _active():
    active = [w for w in _windows() if w.active]
    if len(active) != 1 or not _window_evidence(active[0].pid, active[0].window_id):
        return _result('unavailable','X11 did not identify one active window with a process ID.')
    win = active[0]
    name = _process_name(win.pid)
    return _result('observed', f'Active X11 window {win.window_id} reports PID {win.pid} '
                   f'({name} in /proc). No window title or contents were read.',
                   pid=win.pid, window_id=win.window_id, executable=name)


def _focused_editor(expected):
    """Already focused is observation, not a successful launch receipt."""
    from li.assistance_apps import RegisteredApps
    try:
        apps=RegisteredApps()
        exe=apps._inspect('editor')
        if exe.identity!=expected:return
        active=[win for win in apps._enumerate('editor',exe) if win.active]
        if len(active)!=1:return
        win=active[0]
        if (win.target_identity==expected and _window_evidence(win.pid,win.window_id)
                and not apps._window_process_unverified(win.pid,exe)
                and apps._inspect('editor').identity==expected):
            return win
    except (ValueError,OSError):
        # A read-only preflight cannot substitute for the launcher's checks.
        return


def _receipt(result, proposal):
    r = result.get('receipt') or {}
    if (result.get('request_state') != 'complete' or not isinstance(r,dict) or
            r.get('capability_id') != 'apps.open' or r.get('target') != vars(proposal.target)):
        return _result('uncertain','No matching desktop receipt. Check the window before trying again.')
    after = r.get('after') or {}
    before = r.get('before') or {}
    identity = proposal.target.identity_digest
    pid, window = after.get('pid'), after.get('window_id')
    activation = after.get('activation')
    windows = before.get('window_ids')
    if (r.get('state') != 'observed' or r.get('uncertainty') or
            not _window_evidence(pid, window) or not isinstance(windows, list) or
            before.get('identity_digest') != identity or after.get('identity_digest') != identity or
            after.get('executable_identity') != identity or
            not ((activation == 'new_window' and window not in windows) or
                 (activation == 'existing_window_became_active' and window in windows and
                  before.get('active_window_id') != window))):
        return _result('failed' if r.get('state') == 'failed' else 'uncertain',
                       'Herizon could not verify a Text Editor window. Check the desktop before retrying.')
    action = 'Opened' if activation == 'new_window' else 'Activated'
    return _result('observed',f'{action} Text Editor (Mousepad). Herizon verified X11 window '
                   f'{window}, PID {pid}, against the reviewed application.',
                   pid=pid, window_id=window, activation=activation, receipt_id=result.get('receipt_id'))


class Desktop:
    def __init__(self, owner):
        self.owner = owner
        self._lock = threading.Lock()
        self._pending = None
        self._epoch = 0

    @property
    def pending(self):
        with self._lock:
            return self._pending is not None and time.monotonic() < self._pending[1]

    @staticmethod
    def _discard(client, request_id):
        if request_id:
            try:
                client.cancel(request_id)
            except (OSError,ValueError,ProtocolError):
                pass  # Local authority is already gone. The service expires proposals.

    def cancel(self):
        with self._lock:
            self._epoch += 1
            item, self._pending = self._pending, None
        if item:
            self._discard(item[2],item[3])
        return item is not None

    def _context(self):
        owner = self.owner
        client = owner.client
        if owner._closed:
            raise PermissionError('Closed client')
        status = owner.status()
        if (status.get('service_state') != 'available' or status.get('ai_enabled') is not True or
                status.get('privacy_paused') is not False or owner._closed or owner.client is not client):
            raise PermissionError('Unavailable session')
        return owner._revision, owner.session_id, _local_display(), os.environ.get('XDG_SESSION_ID')

    def _preview(self):
        owner = self.owner
        with self._lock:
            epoch = self._epoch
        client = owner.client
        context = self._context()
        response = client.request('propose', {'capability_id':'apps.open','target_id':'editor',
                                              'arguments':{}},owner._context())
        request_id = response.get('request_id')
        try:
            if response.get('state') == 'accepted' and request_id:
                response = client.wait(request_id)
            if response.get('state') != 'complete' or not request_id:
                raise PermissionError('Unavailable desktop service')
            proposal = decode_proposal(response['payload']['result']['proposal'])
            expiry = datetime.fromisoformat(proposal.expires_at_utc.replace('Z','+00:00'))
            seconds = (expiry - datetime.now(timezone.utc)).total_seconds()
            if (seconds <= 0 or proposal.target.kind != 'application' or proposal.target.stable_id != 'editor'
                    or proposal.capability_id != 'apps.open' or proposal.arguments
                    or proposal.privilege != 'Current user'
                    or proposal.precondition_digest != proposal.target.identity_digest):
                raise PermissionError('Invalid application preview')
            token = secrets.token_hex(6)
            with self._lock:
                if (epoch != self._epoch or owner._closed or owner.client is not client or
                        (owner._revision, owner.session_id) != context[:2]):
                    raise PermissionError('Cancelled desktop request')
                self._pending = (token,time.monotonic()+min(seconds,60),client,request_id,context,proposal)
            request_id = None
            return _result('review','Herizon can open or activate Text Editor (Mousepad) on your desktop '
                           'as the current user, without sending a filename or typing into it. '
                           f'To proceed within 60 seconds type /desktop approve {token} '
                           'or use /desktop cancel. Nothing has opened yet.',token=token)
        finally:
            self._discard(client,request_id)

    def _approve(self, command):
        with self._lock:
            item, self._pending = self._pending, None
            epoch = self._epoch
        if not item:
            return _result('denied','No pending editor request. Ask to open Text Editor first.')
        token,expiry,client,request_id,context,proposal = item
        try:
            if (command != 'approve '+token or time.monotonic() >= expiry or
                    client is not self.owner.client or self._context() != context):
                return _result('denied','Review expired or did not match. Nothing was launched.')
            active=_focused_editor(proposal.target)
            with self._lock:
                if (self._epoch != epoch or self.owner._closed or time.monotonic() >= expiry
                        or self.owner.client is not client or (self.owner._revision, self.owner.session_id) != context[:2]):
                    return _result('denied','Review cancelled or expired. Nothing was launched.')
            if active is not None:
                return _result('observed',f'Text Editor (Mousepad) is already active in X11 window '
                               f'{active.window_id}, PID {active.pid}. No new launch was requested.',
                               pid=active.pid,window_id=active.window_id,activation='already_active')
            request_id = None
            return _receipt(self.owner._operation('confirm',{'proposal_id':proposal.proposal_id}),proposal)
        finally:
            self._discard(client,request_id)

    def query(self, args):
        command = args.strip() if isinstance(args,str) else 'unsupported'
        try:
            if command.startswith('approve '):
                return self._approve(command)
            had = self.cancel()
            if command == 'cancel':
                return _result('cancelled' if had else 'idle',
                               'Editor request cancelled.' if had else 'No pending editor request.')
            if command == 'screen':
                return _result('available', "I can't see your screen or read what's in your windows. "
                               "Use /desktop active to check which app has focus on X11. "
                               "If you describe what you see, I can help you work through it.")
            if command == 'files':
                return _result('available', 'Open the Applications menu and choose File Manager (Thunar). '
                               'Choose Home in the sidebar, then open a folder such as Documents or Downloads. '
                               'To search approved local folders here, try /find "project notes". '
                               'I have not searched or opened any files.')
            if command == 'editor':
                return self._preview()
            if command in ('active','status',''):
                self._context()
                if command == 'active':
                    return _active()
                return _result('available','Herizon native desktop service is available. '
                               'Use /desktop active to inspect the focused X11 app or '
                               '/desktop editor to review opening Mousepad. No action sent.')
            return _result('unsupported','No command sent. Herizon can inspect the active window '
                           'with /desktop active and review opening Text Editor with /desktop editor. '
                           'Other registered actions use /plan. NVIDIA NOCA is separate. Try /noca capabilities.')
        except (OSError,ValueError,ProtocolError,KeyError,TypeError,AttributeError):
            if command.startswith('approve '):
                return _result('uncertain','No verified launch receipt. Check your desktop and assistance settings.')
            return _result('unavailable','Herizon desktop unavailable. Check local X11 login, '
                           'Pause assistance, the assistance service and Mousepad installation.')
