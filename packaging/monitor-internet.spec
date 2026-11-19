# -*- mode: python ; coding: utf-8 -*-
# Receita do PyInstaller. Uso: pyinstaller packaging/monitor-internet.spec --noconfirm
import os
import sys

here = os.path.abspath(SPECPATH)
root = os.path.dirname(here)
icon = os.path.join(here, "icon.ico") if sys.platform == "win32" else None

# Módulos grandes que o app não usa.
excludes = [
    "tkinter", "PySide6.QtQml", "PySide6.QtQuick", "PySide6.QtWebEngineCore",
    "PySide6.QtWebEngineWidgets", "PySide6.Qt3DCore", "PySide6.QtMultimedia", "PySide6.QtSql",
    "PySide6.QtPdf", "matplotlib.backends.backend_qtagg",
    "matplotlib.backends.backend_qt", "matplotlib.backends.backend_tkagg", "IPython",
    "pytest", "scipy", "pandas", "OpenGL", "pyqtgraph.opengl", "pyqtgraph.examples",
]

a = Analysis(
    [os.path.join(here, "run_app.py")],
    pathex=[os.path.join(root, "src")],
    binaries=[],
    datas=[],
    hiddenimports=["netmonitor.ping.windows", "netmonitor.ping.linux", "netmonitor.wifi.windows",
                   "netmonitor.wifi.linux", "matplotlib.backends.backend_agg"],
    hookspath=[],
    runtime_hooks=[],
    excludes=excludes,
    noarchive=False,
)
pyz = PYZ(a.pure)
exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name="MonitorInternet",
    debug=False,
    strip=False,
    upx=False,
    console=False,
    icon=icon,
)
coll = COLLECT(exe, a.binaries, a.datas, strip=False, upx=False, name="MonitorInternet")
