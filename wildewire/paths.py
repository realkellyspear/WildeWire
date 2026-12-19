"""PyInstaller-safe path resolution for bundled assets, UI files, and schema.sql."""

from __future__ import annotations

import sys
from importlib import resources
from pathlib import Path


def is_frozen() -> bool:
    """Return True when running inside a PyInstaller frozen bundle."""
    return bool(getattr(sys, "frozen", False) and hasattr(sys, "_MEIPASS"))


def get_package_root() -> Path:
    """Return the wildewire package root in both dev mode and PyInstaller _MEIPASS."""
    if is_frozen():
        meipass = Path(getattr(sys, "_MEIPASS"))
        candidate = meipass / "wildewire"
        if candidate.exists():
            return candidate
        return meipass
    return Path(__file__).resolve().parent


def get_asset_path(filename: str) -> Path:
    """Resolve a bundled image asset across dev, package, and PyInstaller _MEIPASS layouts."""
    pkg_root = get_package_root()
    candidates = [
        pkg_root / "assets" / filename,
        pkg_root.parent / "assets" / filename,
        Path(__file__).resolve().parent / "assets" / filename,
        Path(__file__).resolve().parent.parent / "assets" / filename,
    ]
    if is_frozen():
        meipass = Path(getattr(sys, "_MEIPASS"))
        candidates.insert(1, meipass / "assets" / filename)

    for candidate in candidates:
        if candidate.is_file():
            return candidate
    raise FileNotFoundError(f"WildeWire asset not found: {filename!r}")


def get_ui_dir() -> Path:
    """Resolve the bundled web UI directory for pywebview."""
    pkg_root = get_package_root()
    candidates = [
        pkg_root / "ui",
        Path(__file__).resolve().parent / "ui",
    ]
    if is_frozen():
        candidates.insert(1, Path(getattr(sys, "_MEIPASS")) / "ui")

    for candidate in candidates:
        if candidate.is_dir():
            return candidate
    raise FileNotFoundError("WildeWire UI directory not found")


def get_schema_sql_text() -> str:
    """Load storage/schema.sql reliably in dev mode and PyInstaller bundles."""
    pkg_root = get_package_root()
    candidates = [
        pkg_root / "storage" / "schema.sql",
        Path(__file__).resolve().parent / "storage" / "schema.sql",
    ]
    if is_frozen():
        candidates.insert(1, Path(getattr(sys, "_MEIPASS")) / "storage" / "schema.sql")

    for candidate in candidates:
        if candidate.is_file():
            return candidate.read_text(encoding="utf-8")

    return (
        resources.files("wildewire.storage")
        .joinpath("schema.sql")
        .read_text(encoding="utf-8")
    )


def get_default_gui_db_path() -> Path:
    """Use ~/.wildewire/radar.db when frozen so the .exe never writes to read-only _MEIPASS."""
    if is_frozen():
        return Path.home() / ".wildewire" / "radar.db"
    return Path("radar.db")
