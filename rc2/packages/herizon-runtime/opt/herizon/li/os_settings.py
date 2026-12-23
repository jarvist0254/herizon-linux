"""Small, atomic, renderer-safe client settings for local front ends.

WORK-08 Linux-native adapter of the read-only ``server/settings.py`` original
(SHA-256 d9e058627a22c9ddc9d728183ec25ab86e890cb57f63bc074f6d6b9f131426dd).
Validation, portable export/import and the contained retrieval-root policy are
kept verbatim; only the import location changes, so
``li.portable_migration_v2`` no longer depends on the optional ``server``
package.
"""
from __future__ import annotations

import copy
import json
import os
from pathlib import Path, PurePosixPath
import threading
from typing import Any, Iterable
import uuid


DEFAULT_SETTINGS: dict[str, Any] = {
    "theme": "system",
    "default_model": "farm/current:qwen38-q2-16k",
    "default_context": 16384,
    "retrieval": {"enabled": False, "root": "."},
    "temperature": 0.2,
    "notifications": True,
    "start_behavior": "restore",
}


class SettingsStore:
    """Validate and atomically replace a single JSON settings document."""

    def __init__(self, path: Path, *, retrieval_root: Path):
        self.path = Path(path)
        self.retrieval_root = Path(retrieval_root).resolve()
        self._lock = threading.RLock()

    def read(self, *, available_routes: Iterable[str] | None = None, persist: bool = True) -> dict[str, Any]:
        """Return valid settings, repairing a saved route that is no longer usable.

        Availability is deliberately supplied by the gateway's current catalog;
        a settings read never probes models or starts lifecycle work itself.
        """
        routes = set(available_routes) if available_routes is not None else None
        with self._lock:
            try:
                value = json.loads(self.path.read_text(encoding="utf-8"))
            except (OSError, ValueError, TypeError):
                return self._with_available_default(copy.deepcopy(DEFAULT_SETTINGS), routes,
                                                    persist=persist)
            if not isinstance(value, dict):
                return self._with_available_default(copy.deepcopy(DEFAULT_SETTINGS), routes,
                                                    persist=persist)
            try:
                validated = self._validate(value, available_routes=None)
            except ValueError:
                return self._with_available_default(copy.deepcopy(DEFAULT_SETTINGS), routes,
                                                    persist=persist)
            try:
                return self._validate(validated, available_routes=routes)
            except ValueError:
                return self._with_available_default(validated, routes, persist=persist)

    def patch(self, changes: dict[str, Any], *, available_routes: Iterable[str]) -> dict[str, Any]:
        if not isinstance(changes, dict):
            raise ValueError("settings patch must be an object")
        routes = set(available_routes)
        with self._lock:
            unknown = set(changes) - set(DEFAULT_SETTINGS)
            if unknown:
                raise ValueError("unknown settings key")
            merged = self.read(available_routes=routes, persist=False)
            for key, value in changes.items():
                if key == "retrieval" and isinstance(value, dict):
                    merged[key] = {**merged[key], **value}
                else:
                    merged[key] = value
            validated = self._validate(merged, available_routes=routes)
            self._write(validated)
            return copy.deepcopy(validated)

    def export_portable_v2(self):
        """Strict explicit-file read: never default malformed state or repair routes."""
        if not self.path.exists():
            return {'settings_present':False, 'value':None}
        value = json.loads(self.path.read_text(encoding='utf-8'))
        value = self._validate(value, available_routes=None)
        relative = value['retrieval'].pop('root')
        value['retrieval']['root_ref'] = {'logical_root_id':'profile', 'relative_path':relative}
        return {'settings_present':True, 'value':value}

    def import_portable_v2(self, record):
        if self.path.exists():
            raise ValueError('settings target already exists')
        if record['settings_present']:
            value = copy.deepcopy(record['value'])
            ref = value['retrieval'].pop('root_ref')
            if set(ref) != {'logical_root_id','relative_path'} or ref['logical_root_id'] != 'profile':
                raise ValueError('invalid settings profile root reference')
            value['retrieval']['root'] = ref['relative_path']
            self._write(self._validate(value, available_routes=None))

    def _with_available_default(self, value: dict[str, Any], routes: set[str] | None,
                                *, persist: bool) -> dict[str, Any]:
        if routes is None:
            return copy.deepcopy(value)
        if not routes:
            raise ValueError("no available models")
        if value["default_model"] in routes:
            validated = self._validate(value, available_routes=routes)
            if persist:
                self._write(validated)
            return validated
        repaired = copy.deepcopy(value)
        preferred = DEFAULT_SETTINGS["default_model"]
        repaired["default_model"] = (preferred if preferred in routes else
                                     "farm/auto" if "farm/auto" in routes else sorted(routes)[0])
        if repaired["default_model"] == preferred:
            repaired["default_context"] = DEFAULT_SETTINGS["default_context"]
        elif repaired["default_model"] == "farm/auto":
            repaired["default_context"] = 8192
        repaired = self._validate(repaired, available_routes=routes)
        if persist:
            self._write(repaired)
        return repaired

    def _validate(self, value: dict[str, Any], available_routes: set[str] | None) -> dict[str, Any]:
        if set(value) != set(DEFAULT_SETTINGS):
            raise ValueError("settings document has unknown or missing keys")
        if value.get("theme") not in {"system", "dark", "light"}:
            raise ValueError("theme is invalid")
        model = value.get("default_model")
        if not isinstance(model, str) or not model:
            raise ValueError("default_model is invalid")
        if available_routes is not None and model not in available_routes:
            raise ValueError("default_model is unavailable")
        context = value.get("default_context")
        if type(context) is not int or not 1024 <= context <= 131072:
            raise ValueError("default_context is invalid")
        retrieval = value.get("retrieval")
        if not isinstance(retrieval, dict) or set(retrieval) != {"enabled", "root"}:
            raise ValueError("retrieval is invalid")
        if type(retrieval["enabled"]) is not bool:
            raise ValueError("retrieval.enabled is invalid")
        root = retrieval["root"]
        if not isinstance(root, str) or not self._contained_root(root):
            raise ValueError("retrieval.root escapes its configured policy")
        temperature = value.get("temperature")
        if isinstance(temperature, bool) or not isinstance(temperature, (int, float)) or not 0 <= temperature <= 2:
            raise ValueError("temperature is invalid")
        if type(value.get("notifications")) is not bool:
            raise ValueError("notifications is invalid")
        if value.get("start_behavior") not in {"restore", "new_chat"}:
            raise ValueError("start_behavior is invalid")
        return copy.deepcopy(value)

    def _contained_root(self, root: str) -> bool:
        if "\\" in root or ":" in root:
            return False
        parsed = PurePosixPath(root)
        if parsed.is_absolute() or ".." in parsed.parts:
            return False
        target = (self.retrieval_root / parsed).resolve()
        try:
            target.relative_to(self.retrieval_root)
        except ValueError:
            return False
        return True

    def _write(self, value: dict[str, Any]) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        temporary = self.path.parent / ("." + self.path.stem + "." + uuid.uuid4().hex + ".tmp")
        try:
            with temporary.open("w", encoding="utf-8") as handle:
                json.dump(value, handle, sort_keys=True, separators=(",", ":"))
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(temporary, self.path)
        finally:
            try:
                temporary.unlink()
            except FileNotFoundError:
                pass
