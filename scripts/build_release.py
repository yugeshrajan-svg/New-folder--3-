"""Build, check and archive the desktop package for the system this runs on.

Windows gives ``WinGoAIResearch-<version>-windows-<arch>.zip`` with the folder that
holds ``WinGoAIResearch.exe``; macOS gives ``WinGoAIResearch-<version>-macos-<arch>.zip``
with ``WinGo AI Research.app``. Each archive gets a SHA-256 file. PyInstaller cannot
cross-compile, so build the Windows package on Windows (or with the included workflow).
"""

from __future__ import annotations

import argparse
import hashlib
import platform
import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from wingo_ai_research import __version__  # noqa: E402


def _arch() -> str:
    machine = platform.machine().lower()
    return {"amd64": "x64", "x86_64": "x64", "arm64": "arm64", "aarch64": "arm64"}.get(
        machine, machine
    )


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--skip-check", action="store_true", help="Do not run check_frozen.py")
    arguments = parser.parse_args()
    dist, work = ROOT / "dist" / "release", ROOT / "build" / "release"
    for folder in (dist, work):
        shutil.rmtree(folder, ignore_errors=True)
    subprocess.run(
        [
            sys.executable,
            "-m",
            "PyInstaller",
            "--noconfirm",
            "--distpath",
            str(dist),
            "--workpath",
            str(work),
            str(ROOT / "WinGoAIResearch.spec"),
        ],
        check=True,
        cwd=ROOT,
    )
    if sys.platform == "win32":
        system, product = "windows", dist / "WinGoAIResearch"
        executable = product / "WinGoAIResearch.exe"
    elif sys.platform == "darwin":
        system, product = "macos", dist / "WinGo AI Research.app"
        executable = product / "Contents" / "MacOS" / "WinGoAIResearch"
    else:
        system, product = sys.platform, dist / "WinGoAIResearch"
        executable = product / "WinGoAIResearch"
    if not arguments.skip_check:
        subprocess.run(
            [sys.executable, str(ROOT / "scripts" / "check_frozen.py"), str(executable)],
            check=True,
        )
    archive = dist / f"WinGoAIResearch-{__version__}-{system}-{_arch()}.zip"
    if sys.platform == "darwin":
        # ditto keeps the bundle's symbolic links and signature intact.
        subprocess.run(
            ["ditto", "-c", "-k", "--sequesterRsrc", "--keepParent", str(product), str(archive)],
            check=True,
        )
    else:
        shutil.make_archive(str(archive.with_suffix("")), "zip", product.parent, product.name)
    digest = hashlib.sha256(archive.read_bytes()).hexdigest()
    archive.with_name(archive.name + ".sha256").write_text(
        f"{digest}  {archive.name}\n", encoding="utf-8"
    )
    print(f"{archive}\nSHA-256 {digest}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
