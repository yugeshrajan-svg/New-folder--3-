# Build on the target system (PyInstaller cannot cross-compile):
#   python scripts/build_release.py
# or directly:
#   python -m PyInstaller --noconfirm --distpath dist/release --workpath build/release WinGoAIResearch.spec
# Windows produces dist/release/WinGoAIResearch/WinGoAIResearch.exe; macOS also produces
# dist/release/WinGo AI Research.app.
import sys
from pathlib import Path

from PyInstaller.utils.hooks import (
    collect_data_files,
    collect_dynamic_libs,
    collect_submodules,
    copy_metadata,
)

sys.path.insert(0, str(Path(SPECPATH) / "src"))
from wingo_ai_research import __version__  # noqa: E402
from wingo_ai_research.diagnostics import PACKAGES  # noqa: E402

project_root = Path(SPECPATH)
extension_files = [
    (str(path), str(Path("chrome_extension") / path.relative_to(project_root / "chrome_extension").parent))
    for path in (project_root / "chrome_extension").rglob("*")
    if path.is_file() and "tests" not in path.relative_to(project_root / "chrome_extension").parts
]
simulator_files = [
    (str(project_root / "examples" / name), "examples")
    for name in ("phase5a-demo.html", "phase5a-demo.js")
]

# All 19 model types: the modelling libraries ship with the app, including their native
# libraries and the data Optuna needs for its storage schema.
modelling = ["sklearn", "xgboost", "lightgbm", "catboost", "optuna", "pandas"]
datas = collect_data_files("tzdata") + extension_files + simulator_files
# Diagnostics report the version of every library in the package.
for package in PACKAGES:
    datas += copy_metadata(package)
binaries = []
hiddenimports = ["tzdata", *collect_submodules("wingo_ai_research")]
for package in ("xgboost", "lightgbm", "catboost"):
    binaries += collect_dynamic_libs(package)
for package in ("xgboost", "optuna", "sklearn"):
    datas += collect_data_files(package)

a = Analysis(
    [str(project_root / "run_desktop.py")],
    pathex=[str(project_root / "src")],
    binaries=binaries,
    datas=datas,
    hiddenimports=hiddenimports + modelling,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    # Not used by the app; keeps the package smaller.
    excludes=["tkinter", "matplotlib", "IPython", "PySide6.QtWebEngineCore",
              "PySide6.QtWebEngineWidgets", "PySide6.Qt3DCore", "plotly", "pytest"],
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
if sys.platform == "darwin":
    app = BUNDLE(
        coll,
        name="WinGo AI Research.app",
        bundle_identifier="local.wingo-ai-research",
        version=__version__,
        info_plist={
            "CFBundleShortVersionString": __version__,
            "CFBundleVersion": __version__,
            "NSHighResolutionCapable": True,
            "LSMinimumSystemVersion": "12.0",
            "NSHumanReadableCopyright": "Local offline research tool",
        },
    )
