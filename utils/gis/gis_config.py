"""
gis_config.py
-------------
Locations, path guards and constants for the GIS database.

Location (the same in the installed app and in development, so large GIS files never land
in the OneDrive-synced project folder):
    %LOCALAPPDATA%\\JarvisMapsAI\\GIS\\
        jarvis_gis.db
        raw\\                 original source files (later stages)
        staging\\             one staging database per import run
        imports\\reports\\    import reports
        exports\\             exports (never overwritten)
        logs\\
        backups\\             backups taken before every activation, rollback and purge
Override: environment variable JARVIS_GIS_DIR (tests use a temporary folder).

Path guards: every file the GIS package writes goes through assert_writable(), which refuses
- the main application database (jarvis_maps.db) and the other stores (geo_cache.db,
  pin_directory.db), by name and by resolved path, including their -wal/-shm/-journal files;
- Excel files;
- anything inside the project's boundaries folder or the project folder itself;
- anything outside the GIS folder.
"""

from __future__ import annotations

import os
import sys
from typing import List

GIS_DIR_ENV = "JARVIS_GIS_DIR"
GIS_DB_NAME = "jarvis_gis.db"
SUBDIRS = ("raw", "staging", os.path.join("imports", "reports"), "exports", "logs", "backups")

STORAGE_EPSG = 4326                 # every geometry is stored in WGS84 (lon, lat)
STORAGE_CRS = "EPSG:4326"
BACKUP_KEEP = 10                    # newest backups kept (plus any an active run refers to)

PROTECTED_DB_NAMES = frozenset({"jarvis_maps.db", "geo_cache.db", "pin_directory.db"})
_SQLITE_SIDE_SUFFIXES = ("-wal", "-shm", "-journal")
PROTECTED_EXTENSIONS = (".xlsx", ".xls", ".xlsm", ".xlsb")


class GisPathError(Exception):
    """A GIS write was aimed at a location the GIS package must never write to."""


def _norm(path: str) -> str:
    return os.path.normcase(os.path.realpath(os.path.abspath(path)))


def project_root() -> str:
    """The application's code folder (the PyInstaller bundle folder when frozen)."""
    if getattr(sys, "frozen", False):
        return getattr(sys, "_MEIPASS", os.path.dirname(sys.executable))
    return os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))


def _local_appdata() -> str:
    base = os.environ.get("LOCALAPPDATA")
    if not base:
        base = os.path.join(os.path.expanduser("~"), "AppData", "Local")
    return base


def _is_within(path: str, folder: str) -> bool:
    p, f = _norm(path), _norm(folder)
    return p == f or p.startswith(f.rstrip("\\/") + os.sep)


def gis_dir() -> str:
    """The GIS data folder. Not created here (see ensure_dirs)."""
    env = os.environ.get(GIS_DIR_ENV, "").strip()
    path = env or os.path.join(_local_appdata(), "JarvisMapsAI", "GIS")
    path = os.path.abspath(path)
    if _is_within(path, project_root()):
        raise GisPathError(
            f"The GIS folder must not be inside the application folder ({project_root()}); got {path}")
    return path


def gis_db_path() -> str:
    return os.path.join(gis_dir(), GIS_DB_NAME)


def subdir(name: str) -> str:
    return os.path.join(gis_dir(), name)


def ensure_dirs() -> str:
    """Creates the GIS folder and its sub-folders. Returns the GIS folder."""
    base = gis_dir()
    for name in ("",) + SUBDIRS:
        os.makedirs(os.path.join(base, name), exist_ok=True)
    return base


def protected_paths() -> List[str]:
    """Every location of the main application database, plus the project's boundaries folder."""
    root = project_root()
    out = [
        os.path.join(root, "jarvis_maps.db"),
        os.path.join(_local_appdata(), "JarvisMapsAI", "jarvis_maps.db"),
    ]
    env_db = os.environ.get("JARVIS_DB_FILE")
    if env_db:
        out.append(env_db)
    return out


def _base_db_name(path: str) -> str:
    name = os.path.basename(path).lower()
    for suf in _SQLITE_SIDE_SUFFIXES:
        if name.endswith(suf):
            name = name[: -len(suf)]
    return name


def assert_writable(path: str) -> str:
    """Returns the absolute path if the GIS package may write it; raises GisPathError otherwise."""
    if not path:
        raise GisPathError("Empty path.")
    abs_path = os.path.abspath(path)
    if _base_db_name(abs_path) in PROTECTED_DB_NAMES:
        raise GisPathError(f"Refusing to write a protected database: {abs_path}")
    if abs_path.lower().endswith(PROTECTED_EXTENSIONS):
        raise GisPathError(f"Refusing to write an Excel file: {abs_path}")
    for p in protected_paths():
        for suf in ("",) + _SQLITE_SIDE_SUFFIXES:
            if _norm(abs_path) == _norm(p + suf):
                raise GisPathError(f"Refusing to write the main application database: {abs_path}")
    root = project_root()
    if _is_within(abs_path, os.path.join(root, "boundaries")):
        raise GisPathError(f"Refusing to write inside the boundaries folder: {abs_path}")
    if _is_within(abs_path, root):
        raise GisPathError(f"Refusing to write inside the application folder: {abs_path}")
    if not _is_within(abs_path, gis_dir()):
        raise GisPathError(f"GIS files may only be written inside {gis_dir()}: {abs_path}")
    return abs_path
