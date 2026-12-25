"""Настройки запуска ArcTune в Windows и минимизации в системный трей."""

from __future__ import annotations

import sys
from contextlib import suppress

from PySide6.QtCore import QSettings

START_WITH_WINDOWS_DEFAULT = True
START_MINIMIZED_DEFAULT = True
CLOSE_TO_TRAY_DEFAULT = True

_RUN_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"
_RUN_VALUE = "ArcTune"


def _settings() -> QSettings:
    return QSettings("ArcTune", "ArcTune")


def _read_bool(key: str, default: bool) -> bool:
    raw = _settings().value(key, default)
    if isinstance(raw, str):
        return raw.strip().lower() in ("1", "true", "yes", "on")
    return bool(raw)


def load_start_with_windows() -> bool:
    return _read_bool("startup/start_with_windows", START_WITH_WINDOWS_DEFAULT)


def save_start_with_windows(enabled: bool) -> None:
    enabled = bool(enabled)
    _settings().setValue("startup/start_with_windows", enabled)
    sync_startup_entry()


def load_start_minimized() -> bool:
    return _read_bool("startup/start_minimized", START_MINIMIZED_DEFAULT)


def save_start_minimized(enabled: bool) -> None:
    _settings().setValue("startup/start_minimized", bool(enabled))
    sync_startup_entry()


def load_close_to_tray() -> bool:
    return _read_bool("startup/close_to_tray", CLOSE_TO_TRAY_DEFAULT)


def save_close_to_tray(enabled: bool) -> None:
    _settings().setValue("startup/close_to_tray", bool(enabled))


def startup_command() -> str:
    """Возвращает команду запуска для реестра Windows."""
    minimized = " --minimized" if load_start_minimized() else ""
    if getattr(sys, "frozen", False):
        return f'"{sys.executable}"{minimized}'
    return f'"{sys.executable}" -m arctuner.gui.main{minimized}'


def sync_startup_entry() -> bool:
    """Синхронно обновляет HKCU Run; на не-Windows возвращает False."""
    if sys.platform != "win32":
        return False

    try:
        import winreg

        key = winreg.CreateKeyEx(
            winreg.HKEY_CURRENT_USER,
            _RUN_KEY,
            0,
            winreg.KEY_SET_VALUE,
        )
        try:
            if load_start_with_windows():
                winreg.SetValueEx(
                    key,
                    _RUN_VALUE,
                    0,
                    winreg.REG_SZ,
                    startup_command(),
                )
            else:
                with suppress(FileNotFoundError):
                    winreg.DeleteValue(key, _RUN_VALUE)
        finally:
            winreg.CloseKey(key)
        return True
    except (OSError, ImportError):
        return False
