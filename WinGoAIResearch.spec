# Build on Windows: python -m PyInstaller --noconfirm WinGoAIResearch.spec
from pathlib import Path
from PyInstaller.utils.hooks import collect_data_files

project_root = Path(SPECPATH)
extension_files = [
    (str(path), str(Path("chrome_extension") / path.relative_to(project_root / "chrome_extension").parent))
    for path in (project_root / "chrome_extension").rglob("*")
    if path.is_file() and "tests" not in path.relative_to(project_root / "chrome_extension").parts
]
a = Analysis(
    [str(project_root / "run_desktop.py")],
    pathex=[str(project_root / "src")],
    binaries=[],
    datas=collect_data_files("tzdata") + extension_files,
    hiddenimports=["tzdata"],
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=["pandas", "sklearn", "xgboost", "tkinter"],
    noarchive=False,
)
pyz = PYZ(a.pure)
exe = EXE(
    pyz, a.scripts, [], exclude_binaries=True,
    name="WinGoAIResearch", debug=False, bootloader_ignore_signals=False,
    strip=False, upx=False, console=False,
)
coll = COLLECT(
    exe, a.binaries, a.datas, strip=False, upx=False, name="WinGoAIResearch",
)
