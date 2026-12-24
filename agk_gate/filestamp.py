"""Which contents a cached reading of a file belongs to.

A modification time alone is not enough: a file rewritten within one tick of the
file system's clock, or put back with its old time (a copy that keeps times, a
version control client), kept the reading of what was there before. A model that
--heal had just mended was then judged by its broken mesh (24 Dec 2026).
"""
from __future__ import annotations

from pathlib import Path


def stamp_of(state) -> tuple:
    """(time, size, file number) of an os.stat_result. A file that was replaced
    (written beside, then moved over) has another number at the same size and time."""
    return state.st_mtime_ns, state.st_size, state.st_ino


def file_stamp(path) -> tuple:
    return stamp_of(Path(path).stat())
