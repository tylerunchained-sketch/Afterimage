"""Build into a fresh directory. Run with an isolated Windows build venv."""
import os
import subprocess
import sys
import tempfile
from pathlib import Path

from PIL import Image
from PySide6.QtWidgets import QApplication

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from afterimage import __version__
from afterimage.ui import icon


def prepare_assets():
    assets = ROOT / "build" / "assets"
    assets.mkdir(exist_ok=True, parents=True)
    app = QApplication([])
    png = assets / "brand.png"
    if not icon("brand", size=128).pixmap(256, 256).save(str(png)):
        raise RuntimeError("Could not render icon")
    with Image.open(png) as img:
        img.save(assets / "afterimage.ico", sizes=[(i, i) for i in (16, 24, 32, 48, 64, 128, 256)])
    app.quit()
    major, minor, patch = __version__.split(".")
    ver = (int(major), int(minor), int(patch), 0)
    (assets / "version.txt").write_text(f"""
VSVersionInfo(ffi=FixedFileInfo(filevers={ver}, prodvers={ver}, mask=63, flags=0,
 OS=0x40004, fileType=1, subtype=0, date=(0,0)), kids=[
 StringFileInfo([StringTable('040904B0', [
 StringStruct('ProductName','Afterimage'), StringStruct('FileDescription','Afterimage'),
 StringStruct('FileVersion','{__version__}'), StringStruct('ProductVersion','{__version__}'),
 StringStruct('LegalCopyright','Afterimage contributors | GPL-3.0-only')])]),
 VarFileInfo([VarStruct('Translation', [1033,1200])])])
""", encoding="utf-8")


def freeze():
    if os.name != "nt" or sys.maxsize < 2**32:
        raise RuntimeError("Windows x64 required")
    prepare_assets()
    out = Path(tempfile.mkdtemp(prefix="windows-", dir=ROOT / "build"))
    subprocess.run([sys.executable, "-m", "PyInstaller", "--distpath", out,
                    "--workpath", out / "work", "--log-level", "WARN",
                    "packaging/Afterimage.spec"], cwd=ROOT, check=True)
    return out / "Afterimage"


if __name__ == "__main__":
    print(freeze())
