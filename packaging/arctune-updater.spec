# -*- mode: python ; coding: utf-8 -*-
"""PyInstaller spec отдельного helper установки обновлений GUI."""

from pathlib import Path

ROOT = Path(SPECPATH).parent  # noqa: F821
SRC = ROOT / "src"
APP_ICON = SRC / "arctuner" / "gui" / "assets" / "arctune.ico"

a = Analysis(
    [str(SRC / "arctuner" / "gui" / "updater_main.py")],
    pathex=[str(SRC)],
    binaries=[],
    datas=[],
    hiddenimports=[],
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=["tkinter", "unittest", "pydoc", "PySide6"],
    noarchive=False,
)

pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    a.binaries,
    a.datas,
    [],
    name="arctune-updater",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    console=False,
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
    icon=str(APP_ICON),
)
