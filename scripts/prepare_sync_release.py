"""Verify frozen source/assets and prepare checksummed archives for a deployment plan."""

from __future__ import annotations

import argparse
import hashlib
import json
import types
import zipfile
from pathlib import Path

from PyInstaller.archive.readers import CArchiveReader


def fingerprint(code):
    return (
        code.co_code,
        code.co_names,
        code.co_varnames,
        code.co_freevars,
        code.co_cellvars,
        code.co_argcount,
        code.co_posonlyargcount,
        code.co_kwonlyargcount,
        code.co_flags,
        tuple(fingerprint(c) if isinstance(c, types.CodeType) else c for c in code.co_consts),
    )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--plan", required=True, type=Path)
    parser.add_argument("--product", required=True, type=Path)
    args = parser.parse_args()
    plan = json.loads(args.plan.read_text())
    root = Path(plan["workspace"]).resolve()
    product = args.product.resolve()
    if not product.is_relative_to(root):
        raise ValueError("The prepared build must be inside the workspace")
    manifest = json.loads((root / "chrome_extension/manifest.json").read_text())
    assert manifest["version"] == plan["version"]
    pyz = CArchiveReader(str(product / "WinGoAIResearch.exe")).open_embedded_archive("PYZ.pyz")
    modules = []
    source = root / "src/wingo_ai_research"
    for file in source.rglob("*.py"):
        parts = list(file.relative_to(source).with_suffix("").parts)
        if parts[-1] == "__init__":
            parts.pop()
        module = ".".join(["wingo_ai_research", *parts])
        original = compile(file.read_bytes(), str(file), "exec", dont_inherit=True)
        assert fingerprint(original) == fingerprint(pyz.extract(module)), module
        modules.append(module)
    extension = [file for file in (root / "chrome_extension").iterdir() if file.is_file()]
    for file in extension:
        assert (
            file.read_bytes() == (product / "_internal/chrome_extension" / file.name).read_bytes()
        )
    files = []
    for file in sorted(product.rglob("*")):
        if file.is_file():
            assert file.suffix not in (".sqlite3", ".db", ".pairing")
            with file.open("rb") as handle:
                digest = hashlib.file_digest(handle, "sha256").hexdigest()
            files.append(
                {
                    "path": str(file.relative_to(product)),
                    "sha256": digest,
                    "bytes": file.stat().st_size,
                }
            )
    archives = []
    for name, assets, base in (
        (
            f"WinGoAIResearch-{plan['version']}-windows-x64.zip",
            [product / row["path"] for row in files],
            product.parent,
        ),
        (
            f"wingo-ai-research-chrome-extension-{plan['version']}.zip",
            extension,
            root / "chrome_extension",
        ),
    ):
        target = product.parent / name
        with zipfile.ZipFile(target, "w", zipfile.ZIP_DEFLATED, compresslevel=6) as archive:
            for file in assets:
                archive.write(file, file.relative_to(base))
        with zipfile.ZipFile(target) as archive:
            assert archive.testzip() is None
        with target.open("rb") as handle:
            digest = hashlib.file_digest(handle, "sha256").hexdigest()
        target.with_name(target.name + ".sha256").write_text(f"{digest}  {target.name}\n")
        archives.append({"path": str(target), "sha256": digest, "bytes": target.stat().st_size})
    plan.update(
        source=str(product), files=files, frozen_modules_verified=len(modules), archives=archives
    )
    args.plan.write_text(json.dumps(plan, indent=2))
    print(
        json.dumps(
            {
                "frozen_modules_verified": len(modules),
                "package_files": len(files),
                "archives": archives,
            }
        ),
        flush=True,
    )


if __name__ == "__main__":
    main()
