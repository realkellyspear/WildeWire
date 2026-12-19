"""Build WildeWire into a standalone Windows .exe via PyInstaller."""

from __future__ import annotations

import argparse
import os
import subprocess
import sys
from pathlib import Path

from PIL import Image

ICON_SIZES: list[tuple[int, int]] = [
    (16, 16),
    (24, 24),
    (32, 32),
    (48, 48),
    (64, 64),
    (128, 128),
    (256, 256),
]


def convert_png_to_ico(png_path: Path, ico_path: Path) -> Path:
    """Convert a PNG logo into a multi-resolution Windows .ico file."""
    if not png_path.is_file():
        raise FileNotFoundError(f"Source PNG icon not found: {png_path}")
    ico_path.parent.mkdir(parents=True, exist_ok=True)
    with Image.open(png_path) as img:
        rgba = img.convert("RGBA")
        rgba.save(ico_path, format="ICO", sizes=ICON_SIZES)
    return ico_path


def build_pyinstaller_args(
    repo_root: Path,
    ico_path: Path,
    *,
    onefile: bool = True,
) -> list[str]:
    """Construct the PyInstaller CLI argument list for WildeWire GUI."""
    sep = os.pathsep
    schema_src = repo_root / "wildewire" / "storage" / "schema.sql"
    ui_src = repo_root / "wildewire" / "ui"
    assets_src = repo_root / "wildewire" / "assets"
    entry = repo_root / "wildewire" / "gui.py"

    args = [
        "--name",
        "WildeWire",
        "--windowed",
        "--onefile" if onefile else "--onedir",
        "--noconfirm",
        "--clean",
        "--icon",
        str(ico_path),
        "--add-data",
        f"{schema_src}{sep}wildewire/storage",
        "--add-data",
        f"{ui_src}{sep}wildewire/ui",
        "--add-data",
        f"{assets_src}{sep}wildewire/assets",
        "--hidden-import",
        "webview.platforms.edgechromium",
        "--hidden-import",
        "clr",
        "--hidden-import",
        "pythonnet",
        "--hidden-import",
        "aiosqlite",
        str(entry),
    ]
    return args


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Package WildeWire Desktop GUI into a Windows .exe."
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Generate the .ico icon and print the PyInstaller command without compiling.",
    )
    parser.add_argument(
        "--onedir",
        action="store_true",
        help="Build an unpacked directory bundle instead of a single-file .exe.",
    )
    parsed = parser.parse_args(argv)

    repo_root = Path(__file__).resolve().parent.parent
    logo_png = repo_root / "wildewire" / "assets" / "wildewire_logo.png"
    ico_path = repo_root / "build" / "wildewire_logo.ico"

    convert_png_to_ico(logo_png, ico_path)
    pyinstaller_args = build_pyinstaller_args(
        repo_root,
        ico_path,
        onefile=not parsed.onedir,
    )
    cmd = [sys.executable, "-m", "PyInstaller", *pyinstaller_args]

    if parsed.dry_run:
        print("Generated icon:", ico_path)
        print("PyInstaller command:", " ".join(cmd))
        return 0

    completed = subprocess.run(cmd, cwd=str(repo_root), check=False)
    return int(completed.returncode)


if __name__ == "__main__":
    raise SystemExit(main())
