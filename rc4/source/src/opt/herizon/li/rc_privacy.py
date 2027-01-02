"""Explicit inspection and removal of the desktop chat's private records.

These operations deliberately do not touch draft files, user documents, search
indexes, other applications' databases, or unresolved action recovery records.
"""
from __future__ import annotations

import os
import stat
from pathlib import Path

from li.assistance_history import HistoryStore, _FILE as HISTORY_FILE
from li.assistance_receipts import ReceiptStore, known_complete
from li.os_assistance_preferences import PreferencesStore, private_directory


def sessions(owner):
    """Return session IDs, excluding unexpected entries without following links."""
    from li.rc_sessions import VALID
    # Initialize choices before creating a new empty sessions directory; an
    # existing directory otherwise denotes a possible legacy installation.
    owner.preferences.load()
    ids = []
    with private_directory(owner._memory_state / 'sessions') as directory:
        for name in os.listdir(directory):
            if name == 'main' or not VALID.fullmatch(name):
                continue
            info = os.stat(name, dir_fd=directory, follow_symlinks=False)
            if stat.S_ISDIR(info.st_mode) and info.st_uid == os.getuid():
                ids.append(name)
    return ['main'] + sorted(ids)


def inspect_chat(owner, key):
    # The session lease prevents a live chat writer from racing the snapshot.
    owner.preferences.load()
    with owner._lease(key):
        return HistoryStore(owner._folder(key)).load()


def delete_chat(owner, key, expected):
    """Delete only the exact history reviewed; preserve unrelated session data."""
    owner.preferences.load()
    if not isinstance(expected, list):
        raise ValueError('Review the conversation before deleting it')
    if not owner._turn.acquire(False):
        raise BlockingIOError('The current conversation is busy')
    try:
        with owner._lease(key) as directory:
            store = HistoryStore(owner._folder(key))
            with store._lock._locked(timeout=2) as history_directory:
                if store._read(history_directory) != expected:
                    raise ValueError('Conversation changed; review it again')
                try:
                    os.unlink(HISTORY_FILE, dir_fd=history_directory)
                    os.fsync(history_directory)
                    deleted = True
                except FileNotFoundError:
                    deleted = False
            if deleted and key == owner.session_id:
                with owner._lock:
                    owner._working.reset()
                    owner._snapshot = None
            return deleted
    finally:
        owner._turn.release()


def _deletable(record):
    """Only known complete outcomes are removable; unknown outcomes stay safe."""
    return known_complete(record)


def inspect_receipts(state_dir):
    """Inspect validated action records, including protected recovery records."""
    PreferencesStore(Path(state_dir)).load()
    store = ReceiptStore(Path(state_dir))
    with store._locked() as directory:
        rows = store._scan(directory)
        # Legacy records belong to another producer; show their presence, not
        # private data this store cannot interpret or delete.
        return [{'name': name, 'record': record, 'removable': _deletable(record)}
                for name, record, _size in sorted(rows)]


def delete_receipts(state_dir, expected):
    """Delete reviewed completed receipts only if the whole snapshot matches."""
    PreferencesStore(Path(state_dir)).load()
    if not isinstance(expected, list):
        raise ValueError('Review the receipts before deleting them')
    store = ReceiptStore(Path(state_dir))
    with store._locked() as directory:
        rows = store._scan(directory)
        current = [{'name': name, 'record': record, 'removable': _deletable(record)}
                   for name, record, _size in sorted(rows)]
        if current != expected:
            raise ValueError('Receipts changed; review them again')
        removed = 0
        for row in current:
            if row['removable']:
                store._unlink(directory, row['name'])
                removed += 1
        return {'removed': removed, 'preserved': len(current) - removed}
