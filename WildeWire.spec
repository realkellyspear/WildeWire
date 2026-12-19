# -*- mode: python ; coding: utf-8 -*-


a = Analysis(
    ['C:/Users/kelly/WildeWire/wildewire/gui.py'],
    pathex=[],
    binaries=[],
    datas=[('C:/Users/kelly/WildeWire/wildewire/storage/schema.sql', 'wildewire/storage'), ('C:/Users/kelly/WildeWire/wildewire/ui', 'wildewire/ui'), ('C:/Users/kelly/WildeWire/wildewire/assets', 'wildewire/assets')],
    hiddenimports=['webview.platforms.edgechromium', 'clr', 'pythonnet', 'aiosqlite'],
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=[],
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
    name='WildeWire',
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=True,
    upx_exclude=[],
    runtime_tmpdir=None,
    console=False,
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
    icon=['C:/Users/kelly/WildeWire/build/wildewire_logo.ico'],
)
