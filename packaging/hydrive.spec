# PyInstaller spec: one self-contained executable with a console window.
#
#   pyinstaller --clean --noconfirm packaging/hydrive.spec   -> dist/hydrive-ui[.exe]
#
# PyInstaller cannot cross-compile: build on each target OS (see
# .github/workflows/build.yml).

import os

from PyInstaller.utils.hooks import collect_submodules

ROOT = os.path.dirname(SPECPATH)

# bleak picks its backend (WinRT / CoreBluetooth / BlueZ) at run time and
# uvicorn its protocol implementations by name: collect them explicitly.
hiddenimports = collect_submodules("bleak") + collect_submodules("uvicorn")

a = Analysis(
    [os.path.join(SPECPATH, "hydrive_exe.py")],
    pathex=[ROOT],
    datas=[(os.path.join(ROOT, "hydrive_ui", "static"), "hydrive_ui/static")],
    hiddenimports=hiddenimports,
    # only used by uvicorn --reload, and the test tooling
    excludes=["watchfiles", "pytest", "tkinter"],
)
pyz = PYZ(a.pure)
exe = EXE(
    pyz,
    a.scripts,
    a.binaries,
    a.datas,
    name="hydrive-ui",
    console=True,  # the console shows the log; closing it stops the server
    upx=False,     # UPX-packed exes trigger more antivirus false positives
    strip=False,
)
