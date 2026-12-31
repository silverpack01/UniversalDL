# -*- mode: python ; coding: utf-8 -*-
"""PyInstaller build for UniversalDL (one-folder, no console window).

The result is ``dist/UniversalDL/UniversalDL.exe``.  ffmpeg/ffprobe are kept
as separate DLLs and executables so the LGPL components stay replaceable.
"""

from PyInstaller.utils.hooks import collect_all, collect_submodules

hiddenimports = []
datas = [
    ("ui", "ui"),
    ("ffmpeg", "ffmpeg"),
    ("js", "js"),
    ("LICENSE.txt", "."),
    ("THIRD_PARTY_NOTICES.txt", "."),
    ("ADULT_CONTENT.txt", "."),
]
binaries = []

for package in ("curl_cffi",):
    pkg_datas, pkg_binaries, pkg_hidden = collect_all(package)
    datas += pkg_datas
    binaries += pkg_binaries
    hiddenimports += pkg_hidden

for package in ("uiautomation", "keyboard", "pyperclip"):
    hiddenimports += collect_submodules(package)

a = Analysis(
    ["UniversalDL.py"],
    pathex=[],
    binaries=binaries,
    datas=datas,
    hiddenimports=hiddenimports,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=[
        "tkinter",
        "pytest",
        "IPython",
        "notebook",
        "PyQt5",
        "PyQt6",
        "PySide2",
    ],
    noarchive=False,
)
pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name="UniversalDL",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    console=False,
    icon="assets/universaldl.ico",
    version="packaging/version_info.txt",
)

coll = COLLECT(
    exe,
    a.binaries,
    a.datas,
    strip=False,
    upx=False,
    name="UniversalDL",
)
