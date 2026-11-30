"""Repository-wide pytest configuration.

pytest keeps a ``<testname>current`` *directory symlink* inside its basetemp for
every test that requested ``tmp_path``. On Windows such a symlink cannot be
removed with ``os.unlink`` (it raises ``PermissionError: [WinError 5]``), so the
next run fails while pytest clears the basetemp left by the previous run.
Removing that tree ourselves with a symlink-aware walk keeps ``pytest``
repeatable without manual cleanup, and is a no-op on POSIX.
"""

from __future__ import annotations

import os
import shutil
from pathlib import Path


def _remove_link(path: Path) -> None:
    """Drop a symlink: directories need ``rmdir``, files need ``unlink``."""
    try:
        if path.is_dir():  # follows the link, so true when the target is a dir
            path.rmdir()
        else:
            path.unlink()
    except OSError:
        try:
            path.unlink()
        except OSError:
            pass


def _remove_tree(path: Path) -> None:
    """Delete ``path`` while tolerating directory symlinks and junctions."""
    if path.is_symlink():
        _remove_link(path)
        return
    if not path.exists():
        return
    for entry in os.scandir(path):
        entry_path = Path(entry.path)
        try:
            is_link = entry.is_symlink()
        except OSError:
            is_link = False
        if is_link:
            _remove_link(entry_path)
        elif entry.is_dir(follow_symlinks=False):
            _remove_tree(entry_path)
        else:
            try:
                entry_path.unlink()
            except PermissionError:
                os.chmod(entry_path, 0o666)
                entry_path.unlink()
    try:
        path.rmdir()
    except OSError:
        shutil.rmtree(path, ignore_errors=True)


def pytest_configure(config) -> None:
    """Clear the previous basetemp before pytest tries to do it itself."""
    basetemp = config.option.basetemp
    if basetemp:
        _remove_tree(Path(str(basetemp)).absolute())
