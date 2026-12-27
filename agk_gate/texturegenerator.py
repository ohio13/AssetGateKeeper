"""TextureGenerator's own pictures: to look at, never to ship (27 Dec 2026).

TextureGenerator (github.com/ohio13/TextureGenerator) writes pictures of what it made next to
the textures: the tile repeated 3 x 3, lit shapes, an overview sheet, test models.
Copied into a project with the set they were judged as textures, and the 1536
pixel tiling pictures failed a 1024 pixel limit. Its own output folder carries an
``.agkignore``; that file stays behind when one material is copied.

A file is only taken for one of them on evidence, because leaving out somebody's
own picture would be a check that silently did not happen:

* it has one of the names below *and* a texture set of the same name is near it, or
* it sits in a ``preview`` folder beside a set whose .json says texgen made it, or
* it is called ``Preview_<Name>_tiling3x3``, which nothing else writes.

``[filters] previews = true`` checks them like any other file.
"""

from __future__ import annotations

import json
import os
import re
from functools import lru_cache
from pathlib import Path
from typing import Optional

from agk_gate.common import TRACKED_SUFFIXES

#: Its quality levels, which are also the names of the folders a set is written to.
_QUALITY = "high|medium|low|ps1|ps1hq|n64|n64hq|n64ci8|snes|nes|dreamcast|saturn|nds|gba"
_TILING = re.compile(r"Preview_.+_tiling3x3(?:_pixels)?", re.IGNORECASE)
_NAMES = tuple(re.compile(pattern, re.IGNORECASE) for pattern in (
    r"Preview_(.+)_(?:sphere|cube|plane|models|pixels|3point|tiling3x3(?:_pixels)?)",
    r"Overview_(.+)",
    r"(.+)_3D_test",
    rf"(.+)_mixed_(?:{_QUALITY})",                       # not Substance's _Mixed_AO, a real map
    r"(.+)_(?:AntiTile|Detail)_preview",
    r"(.+)_models(?:_n64)?", r"(.+)_floor_AB",          # its test models
))
#: The folders one material's sets are in, beside or above its pictures.
_SET_FOLDERS = re.compile(rf"{_QUALITY}|variant_[a-z]", re.IGNORECASE)
_BASE_COLOUR = re.compile(r"(?:T_)?(.+)_(?:base_?colou?r|albedo|d)", re.IGNORECASE)
#: How far above a picture its material's folder can be
#: (<Material>/preview/variant_B/high/<picture>).
_LEVELS_UP = 3
_MANIFEST_LIMIT = 4 * 1024 * 1024


def _key(name: str) -> str:
    """One spelling for ``T_CastleWall``, ``CastleWall`` and ``castle_wall``."""
    return re.sub(r"[\W_]+", "", re.sub(r"^T_", "", name, flags=re.IGNORECASE)).lower()


def is_preview(path: Path, root: Optional[Path] = None) -> bool:
    """Is ``path`` a picture or test model TextureGenerator made to be looked at?

    Nothing above ``root`` (the scanned folder) is read."""
    path = Path(path)
    if path.suffix.lower() not in TRACKED_SUFFIXES:
        return False
    if _TILING.fullmatch(path.stem):
        return True
    names = {_key(match.group(1)) for match in (pattern.fullmatch(path.stem) for pattern in _NAMES) if match}
    overview = path.stem.lower() == "overview"
    in_preview = any(part.lower() == "preview" for part in path.parts[-_LEVELS_UP - 2:-1])
    if not (names or overview or in_preview):
        return False
    names |= {name[:-1] for name in names if len(name) > 1}     # variant B of CastleWall: CastleWallB
    below = ""
    for folder in _above(path.parent, root):
        if overview and (folder / "auto_summary.json").is_file():
            return True
        made, named = _sets_near(folder)
        if names & named:
            return True
        if made and below == "preview":            # the material's folder, holding "preview"
            return True
        below = folder.name.lower()
    return False


def _above(folder: Path, root: Optional[Path]) -> list:
    """``folder`` and the ones above it, up to _LEVELS_UP and not past ``root``."""
    found = []
    for candidate in (folder, *folder.parents):
        found.append(candidate)
        if len(found) > _LEVELS_UP or (root is not None and candidate == Path(root)):
            break
    return found


def _sets_near(folder: Path) -> tuple:
    """(did texgen write a set here, the names of the sets) for a material's folder:
    itself and its quality folders (high, n64, variant_B/high ...)."""
    made, named = False, frozenset()
    waiting = [(folder, 0)]
    while waiting:
        here, depth = waiting.pop()
        try:
            stamp = os.stat(here).st_mtime_ns
        except OSError:
            continue
        said, names, folders = _sets_in(str(here), stamp)
        made, named = made or said, named | names
        if depth < 2:
            waiting.extend((here / name, depth + 1) for name in folders)
    return made, named


@lru_cache(maxsize=4096)
def _sets_in(folder: str, _stamp: int) -> tuple:
    """(texgen wrote a set here, set names, quality folders) of one folder."""
    made, names, folders = False, set(), []
    try:
        entries = list(os.scandir(folder))
    except OSError:
        return False, frozenset(), ()
    for entry in entries:
        stem, suffix = os.path.splitext(entry.name)
        try:
            if entry.is_dir(follow_symlinks=False):
                if _SET_FOLDERS.fullmatch(entry.name):
                    folders.append(entry.name)
            elif suffix.lower() == ".json" and stem.lower().startswith("t_"):
                if _is_manifest(entry):
                    made = True
                    names.add(_key(stem))
            elif suffix.lower() in TRACKED_SUFFIXES:
                match = _BASE_COLOUR.fullmatch(stem)
                if match:
                    names.add(_key(match.group(1)))
        except OSError:
            continue
    return made, frozenset(names), tuple(folders)


def _is_manifest(entry: os.DirEntry) -> bool:
    """Does this T_<Name>.json say that texgen wrote it?"""
    if entry.stat().st_size > _MANIFEST_LIMIT:
        return False
    try:
        with open(entry.path, encoding="utf-8", errors="replace") as handle:
            document = json.load(handle)
    except (OSError, ValueError, RecursionError):
        return False
    return isinstance(document, dict) and str(document.get("generator", "")).lower().startswith("texgen")
