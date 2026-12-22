"""Builds dist/SilverPalaceModManager.exe with PyInstaller.

    pip install pyinstaller -r requirements.txt
    python tools/build_exe.py
"""
import os
import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
BUILD = ROOT / "build"
VERSION = re.search(r'APP_VERSION = "([\d.]+)"', (ROOT / "app.py").read_text("utf-8")).group(1)
nums = tuple(int(x) for x in (VERSION.split(".") + ["0"] * 4)[:4])

# Windows "Details" tab of the exe (product name, description, version)
VERSION_INFO = f"""
VSVersionInfo(
  ffi=FixedFileInfo(filevers={nums}, prodvers={nums}, mask=0x3f, flags=0x0, OS=0x40004,
                    fileType=0x1, subtype=0x0, date=(0, 0)),
  kids=[
    StringFileInfo([StringTable('040904B0', [
      StringStruct('ProductName', 'Silver Palace Mod Manager'),
      StringStruct('FileDescription', 'Silver Palace Mod Manager'),
      StringStruct('InternalName', 'SilverPalaceModManager'),
      StringStruct('OriginalFilename', 'SilverPalaceModManager.exe'),
      StringStruct('FileVersion', '{VERSION}'),
      StringStruct('ProductVersion', '{VERSION}'),
      StringStruct('LegalCopyright', 'Open source. Not affiliated with Silver Palace or GameBanana.')])]),
    VarFileInfo([VarStruct('Translation', [0x0409, 1200])])
  ]
)
"""

BUILD.mkdir(exist_ok=True)
vfile = BUILD / "version_info.txt"
vfile.write_text(VERSION_INFO, "utf-8")

subprocess.check_call([
    sys.executable, "-m", "PyInstaller", "--noconfirm", "--clean", "--onefile", "--windowed",
    "--name", "SilverPalaceModManager",
    "--icon", str(ROOT / "ui" / "icon.ico"),
    "--version-file", str(vfile),
    "--add-data", f"{ROOT / 'ui'}{os.pathsep}ui",
    # the file dialog code runs via exec(), so tell PyInstaller to bundle tkinter
    "--hidden-import", "tkinter", "--hidden-import", "tkinter.filedialog",
    "--workpath", str(BUILD), "--specpath", str(BUILD), "--distpath", str(ROOT / "dist"),
    str(ROOT / "app.py"),
], cwd=ROOT)
print("Done:", ROOT / "dist" / "SilverPalaceModManager.exe", "version", VERSION)
