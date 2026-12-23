# -*- mode: python ; coding: utf-8 -*-
from PyInstaller.utils.hooks import collect_data_files, collect_submodules


def _filtered_data(pkg: str):
    out = []
    for src, dst in collect_data_files(pkg):
        low = src.lower()
        if low.endswith((".pdb", ".xml", ".jar")):
            continue
        out.append((src, dst))
    return out


datas = [
    ("frontend", "frontend"),
    ("assets", "assets"),
]
datas += collect_data_files("certifi")
datas += collect_data_files("imageio_ffmpeg")
datas += _filtered_data("webview")
datas += _filtered_data("pythonnet")
datas += _filtered_data("clr_loader")

binaries = []

hiddenimports = [
    "pystray._win32",
    "certifi",
    "imageio_ffmpeg",
    "httpx",
    "httpcore",
    "h11",
    "anyio",
    "idna",
    "sqlite3",
    "webview",
    "webview.platforms.winforms",
    "webview.platforms.edgechromium",
    "pythonnet",
    "clr",
    "clr_loader",
    "clr_loader.ffi",
    "clr_loader.netfx",
    "cffi",
    "bottle",
    "proxy_tools",
]
hiddenimports += collect_submodules("backend")

a = Analysis(
    ["run.py"],
    pathex=["."],
    binaries=binaries,
    datas=datas,
    hiddenimports=hiddenimports,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=[
        "tkinter",
        "matplotlib",
        "numpy",
        "pandas",
        "scipy",
        "pytest",
        "IPython",
    ],
    noarchive=False,
    optimize=0,
)

pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    a.binaries,
    a.datas,
    [],
    name="PureDy",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    upx_exclude=[],
    runtime_tmpdir=None,
    console=False,
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
    icon="assets/puredy.ico",
)
