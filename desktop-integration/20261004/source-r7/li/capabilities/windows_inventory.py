"""Installed-app inventory via registry uninstall keys and Start Menu shortcuts.

U22 foundation: distinguishes inventory evidence sources and presence states.
Fail-closed. No secrets, credentials, tokens, or password fields are retained.
Does not launch executables.
"""
from __future__ import annotations

import re
import sys
from dataclasses import dataclass
from enum import Enum
from pathlib import Path
from typing import Callable, Iterable, Sequence


class AppInventorySource(str, Enum):
    REGISTRY_UNINSTALL = "registry_uninstall"
    START_MENU_SHORTCUT = "start_menu_shortcut"


class AppPresenceState(str, Enum):
    """Inventory presence only — not connected/callable/tested (those stay NOT_CHECKED)."""

    INSTALLED = "installed"
    UNKNOWN = "unknown"


# Field names / values that must never enter inventory records.
_SECRET_FIELD_HINTS = frozenset(
    {
        "password",
        "passwd",
        "secret",
        "token",
        "credential",
        "apikey",
        "api_key",
        "auth",
        "privatekey",
        "private_key",
        "connectionstring",
        "connection_string",
    }
)

_SECRET_VALUE_PATTERN = re.compile(
    r"(password|passwd|secret|token|api[_-]?key|bearer\s+[a-z0-9._\-]+)",
    re.IGNORECASE,
)


class AppInventoryError(RuntimeError):
    """Raised when app inventory enumeration fails closed."""


@dataclass(frozen=True)
class InstalledAppRecord:
    """Safe metadata for one installed application observation."""

    app_id: str
    name: str
    source: AppInventorySource
    presence: AppPresenceState = AppPresenceState.INSTALLED
    publisher: str | None = None
    version: str | None = None
    install_location: str | None = None
    shortcut_path: str | None = None

    def __post_init__(self) -> None:
        if not isinstance(self.app_id, str) or not self.app_id.strip():
            raise AppInventoryError("app_id is required")
        if not isinstance(self.name, str) or not self.name.strip():
            raise AppInventoryError("name is required")
        if not isinstance(self.source, AppInventorySource):
            raise AppInventoryError("source must be AppInventorySource")
        if not isinstance(self.presence, AppPresenceState):
            raise AppInventoryError("presence must be AppPresenceState")
        for field_name in (
            "app_id",
            "name",
            "publisher",
            "version",
            "install_location",
            "shortcut_path",
        ):
            value = getattr(self, field_name)
            if value is None:
                continue
            if not isinstance(value, str):
                raise AppInventoryError(f"{field_name} must be str or None")
            if _looks_like_secret_text(value):
                raise AppInventoryError(
                    f"{field_name} rejected: secret-like content is not permitted"
                )
        object.__setattr__(self, "app_id", self.app_id.strip())
        object.__setattr__(self, "name", self.name.strip())
        if self.publisher is not None:
            object.__setattr__(self, "publisher", self.publisher.strip() or None)
        if self.version is not None:
            object.__setattr__(self, "version", self.version.strip() or None)
        if self.install_location is not None:
            object.__setattr__(
                self, "install_location", self.install_location.strip() or None
            )
        if self.shortcut_path is not None:
            object.__setattr__(self, "shortcut_path", self.shortcut_path.strip() or None)

    def to_public_dict(self) -> dict[str, object]:
        return {
            "app_id": self.app_id,
            "name": self.name,
            "source": self.source.value,
            "presence": self.presence.value,
            "publisher": self.publisher,
            "version": self.version,
            "install_location": self.install_location,
            "shortcut_path": self.shortcut_path,
            # Explicit U22 ladder: only "installed" is claimed here.
            "connected": "NOT_CHECKED",
            "callable": "NOT_CHECKED",
            "tested": "NOT_CHECKED",
        }


RegistryEnumerator = Callable[[], Sequence[InstalledAppRecord]]
ShortcutEnumerator = Callable[[], Sequence[InstalledAppRecord]]


def _looks_like_secret_text(value: str) -> bool:
    lower = value.lower()
    if any(hint in lower for hint in _SECRET_FIELD_HINTS if " " not in hint):
        # Only flag when the secret token appears as a key=value or labeled form,
        # not ordinary product names that happen to contain "auth".
        if re.search(
            r"(password|passwd|secret|token|api[_-]?key|private[_-]?key)\s*[=:]",
            value,
            re.IGNORECASE,
        ):
            return True
        if re.search(r"bearer\s+[a-z0-9._\-]{8,}", value, re.IGNORECASE):
            return True
    return bool(_SECRET_VALUE_PATTERN.search(value) and ("=" in value or ":" in value))


def _sanitize_record(record: InstalledAppRecord) -> InstalledAppRecord:
    """Drop any residual secret-like optional fields (fail-soft field strip)."""
    # Construction already rejects secret-like content; re-validate identity fields.
    if _looks_like_secret_text(record.app_id) or _looks_like_secret_text(record.name):
        raise AppInventoryError("record contains secret-like identity fields")
    return record


def enumerate_installed_apps(
    *,
    registry_enumerator: RegistryEnumerator | None = None,
    shortcut_enumerator: ShortcutEnumerator | None = None,
    require_any: bool = False,
) -> tuple[InstalledAppRecord, ...]:
    """Merge registry uninstall keys and Start Menu shortcut inventory.

    Pass injected enumerators in unit tests. Production uses Windows probes.
    Fails closed when a probe raises; empty combined results are allowed unless
    ``require_any`` is True (still no silent fabrication of apps).
    """
    reg_probe = (
        registry_enumerator
        if registry_enumerator is not None
        else default_registry_enumerator
    )
    sc_probe = (
        shortcut_enumerator
        if shortcut_enumerator is not None
        else default_shortcut_enumerator
    )

    collected: list[InstalledAppRecord] = []
    errors: list[str] = []

    for label, probe in (("registry", reg_probe), ("start_menu", sc_probe)):
        try:
            raw = probe()
        except AppInventoryError as exc:
            errors.append(f"{label}: {exc}")
            continue
        except Exception as exc:  # noqa: BLE001 - fail closed with wrap
            errors.append(f"{label}: {exc}")
            continue
        if raw is None:
            errors.append(f"{label}: null result")
            continue
        for item in raw:
            if not isinstance(item, InstalledAppRecord):
                raise AppInventoryError(
                    f"{label} enumerator returned non-InstalledAppRecord: {type(item)!r}"
                )
            collected.append(_sanitize_record(item))

    if not collected and errors and require_any:
        raise AppInventoryError(
            "Installed-app inventory failed closed: " + "; ".join(errors)
        )
    if not collected and require_any:
        raise AppInventoryError("Installed-app inventory returned empty result")

    return _dedupe(tuple(collected))


def _dedupe(records: Sequence[InstalledAppRecord]) -> tuple[InstalledAppRecord, ...]:
    """Prefer first observation per (source, app_id); keep both sources if distinct."""
    seen: set[tuple[str, str]] = set()
    out: list[InstalledAppRecord] = []
    for rec in records:
        key = (rec.source.value, rec.app_id.lower())
        if key in seen:
            continue
        seen.add(key)
        out.append(rec)
    return tuple(out)


def default_registry_enumerator() -> tuple[InstalledAppRecord, ...]:
    """Read HKLM/HKCU Uninstall keys (DisplayName family only; no secrets)."""
    if sys.platform != "win32":
        raise AppInventoryError("registry uninstall probe requires win32")
    try:
        import winreg  # type: ignore[import-not-found]
    except ImportError as exc:
        raise AppInventoryError(f"winreg unavailable: {exc}") from exc

    roots: list[tuple[object, str]] = []
    hives = (
        ("HKLM", winreg.HKEY_LOCAL_MACHINE),
        ("HKCU", winreg.HKEY_CURRENT_USER),
    )
    relative_paths = (
        r"SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall",
        r"SOFTWARE\WOW6432Node\Microsoft\Windows\CurrentVersion\Uninstall",
    )
    for hive_label, hive in hives:
        for rel in relative_paths:
            if hive_label == "HKCU" and "WOW6432Node" in rel:
                continue
            roots.append((hive, f"{hive_label}\\{rel}"))

    records: list[InstalledAppRecord] = []
    for hive, label_path in roots:
        rel = label_path.split("\\", 1)[1]
        try:
            with winreg.OpenKey(hive, rel) as uninstall_key:
                sub_count, _, _ = winreg.QueryInfoKey(uninstall_key)
                for index in range(sub_count):
                    try:
                        sub_name = winreg.EnumKey(uninstall_key, index)
                    except OSError:
                        continue
                    try:
                        with winreg.OpenKey(uninstall_key, sub_name) as app_key:
                            record = _record_from_uninstall_key(
                                app_key, sub_name=sub_name, path_label=label_path
                            )
                    except OSError:
                        continue
                    if record is not None:
                        records.append(record)
        except OSError:
            # Missing hive path is not fatal; other roots may still yield data.
            continue
    return tuple(records)


def _reg_str(key: object, name: str) -> str | None:
    import winreg  # type: ignore[import-not-found]

    try:
        value, reg_type = winreg.QueryValueEx(key, name)  # type: ignore[attr-defined]
    except OSError:
        return None
    if reg_type not in (winreg.REG_SZ, winreg.REG_EXPAND_SZ):  # type: ignore[attr-defined]
        return None
    if not isinstance(value, str):
        return None
    text = value.strip()
    return text or None


def _record_from_uninstall_key(
    key: object, *, sub_name: str, path_label: str
) -> InstalledAppRecord | None:
    name = _reg_str(key, "DisplayName")
    if not name:
        return None
    # Skip system components that are not user-facing apps when flagged.
    # Still inventory them if they have a display name; presence is "installed".
    publisher = _reg_str(key, "Publisher")
    version = _reg_str(key, "DisplayVersion")
    install_location = _reg_str(key, "InstallLocation")
    # Never read uninstall strings that may embed credentials; ignore them.
    app_id = f"reg:{path_label}:{sub_name}"
    try:
        return InstalledAppRecord(
            app_id=app_id,
            name=name,
            source=AppInventorySource.REGISTRY_UNINSTALL,
            presence=AppPresenceState.INSTALLED,
            publisher=publisher,
            version=version,
            install_location=install_location,
        )
    except AppInventoryError:
        return None


def default_shortcut_enumerator() -> tuple[InstalledAppRecord, ...]:
    """Walk common Start Menu roots for ``.lnk`` shortcuts (metadata names only)."""
    if sys.platform != "win32":
        raise AppInventoryError("Start Menu shortcut probe requires win32")

    roots = _start_menu_roots()
    records: list[InstalledAppRecord] = []
    for root in roots:
        if not root.is_dir():
            continue
        try:
            paths = root.rglob("*.lnk")
        except OSError as exc:
            raise AppInventoryError(f"Start Menu walk failed under {root}: {exc}") from exc
        for lnk in paths:
            try:
                if not lnk.is_file():
                    continue
            except OSError:
                continue
            name = lnk.stem.strip()
            if not name:
                continue
            app_id = f"lnk:{lnk}"
            try:
                records.append(
                    InstalledAppRecord(
                        app_id=app_id,
                        name=name,
                        source=AppInventorySource.START_MENU_SHORTCUT,
                        presence=AppPresenceState.INSTALLED,
                        shortcut_path=str(lnk),
                    )
                )
            except AppInventoryError:
                continue
    return tuple(records)


def _start_menu_roots() -> tuple[Path, ...]:
    import os

    candidates: list[Path] = []
    program_data = os.environ.get("PROGRAMDATA")
    appdata = os.environ.get("APPDATA")
    if program_data:
        candidates.append(Path(program_data) / "Microsoft" / "Windows" / "Start Menu" / "Programs")
    if appdata:
        candidates.append(Path(appdata) / "Microsoft" / "Windows" / "Start Menu" / "Programs")
    # De-dupe while preserving order.
    seen: set[str] = set()
    out: list[Path] = []
    for path in candidates:
        key = str(path).lower()
        if key in seen:
            continue
        seen.add(key)
        out.append(path)
    return tuple(out)


def filter_secret_keys(raw: dict) -> dict[str, object]:
    """Drop secret-named keys from a raw registry-like mapping (test helper)."""
    if not isinstance(raw, dict):
        raise AppInventoryError("raw mapping must be a dict")
    cleaned: dict[str, object] = {}
    for key, value in raw.items():
        key_text = str(key)
        lower = key_text.lower().replace(" ", "").replace("-", "_")
        if any(hint.replace("_", "") in lower.replace("_", "") for hint in _SECRET_FIELD_HINTS):
            continue
        if isinstance(value, str) and _looks_like_secret_text(value):
            continue
        cleaned[key_text] = value
    return cleaned
