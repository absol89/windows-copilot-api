# -*- mode: python ; coding: utf-8 -*-
# The release build: python -m PyInstaller --noconfirm --clean CopilotEveGateway.spec
from PyInstaller.utils.hooks import collect_all

datas = []
binaries = []
hiddenimports = []
for package in ('curl_cffi', 'playwright', 'uvicorn', 'fastapi'):
    collected = collect_all(package)
    datas += collected[0]; binaries += collected[1]; hiddenimports += collected[2]

a = Analysis(
    ['app.py'],
    binaries=binaries,
    datas=datas,
    hiddenimports=hiddenimports,
    noarchive=False,
    optimize=0,
)
pyz = PYZ(a.pure)
exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name='CopilotEveGateway',
    console=True,
)
coll = COLLECT(exe, a.binaries, a.datas, name='CopilotEveGateway')
