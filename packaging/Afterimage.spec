from pathlib import Path
from PyInstaller.utils.hooks import collect_submodules, collect_delvewheel_libs_directory

root = Path(SPECPATH).parent
assets = root / "build" / "assets"
datas, binaries = collect_delvewheel_libs_directory("av")
a = Analysis([str(root / "packaging" / "entry.py")], pathex=[str(root)],
             datas=datas, binaries=binaries, hiddenimports=collect_submodules("av"),
             excludes=["tkinter", "cv2", "onnxruntime", "PySide6.QtTest"])
pyz = PYZ(a.pure)

def launcher(name, console):
    return EXE(pyz, a.scripts, [], name=name, console=console, exclude_binaries=True,
               icon=str(assets / "afterimage.ico"), version=str(assets / "version.txt"),
               upx=False)

desktop = launcher("Afterimage", False)
cli = launcher("Afterimage-CLI", True)
dist = COLLECT(desktop, cli, a.binaries, a.datas, name="Afterimage", upx=False)
