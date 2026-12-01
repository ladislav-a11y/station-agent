# -*- mode: python ; coding: utf-8 -*-


a = Analysis(
    ['station_agent/cli.py'],
    pathex=[],
    binaries=[],
    datas=[('config.example.yaml', '.'), ('station_agent/web', 'station_agent/web')],
    hiddenimports=['station_agent.adapters.mock', 'station_agent.adapters.telnet_source', 'station_agent.adapters.polling', 'station_agent.adapters.qrz', 'station_agent.rig.mock_rig', 'station_agent.web.server', 'station_agent.cli'],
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
    name='StationAgent',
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
)
