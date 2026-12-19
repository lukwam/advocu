"""Writing files safely, with atomic replacement and private permissions."""

import os
import secrets
import stat
from pathlib import Path


def write_file(path: Path, data: bytes, overwrite: bool = False, mode: int | None = None) -> Path:
    """Write ``data`` to ``path``, creating its directory, and return the path.

    Without ``overwrite``, the file is created exclusively: if anything exists
    at ``path`` when it's created, even a file another process made a moment
    ago or a symlink (dangling or not), FileExistsError is raised and nothing
    is changed. A failed write removes the partial file.

    With ``overwrite``, the data is written to a temporary file next to ``path``
    and moved into place, so a failed write leaves any existing file intact.
    A symlink at ``path`` is replaced by the new file, not followed, and a
    replaced file keeps its permissions unless ``mode`` is passed. The temporary
    file is private (0600) from the moment it's created.
    """
    path.parent.mkdir(parents=True, exist_ok=True)
    if not overwrite:
        fd = os.open(
            path,
            os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_BINARY", 0),
            0o666 if mode is None else mode,
        )
        try:
            with os.fdopen(fd, "wb") as file:
                file.write(data)
            if mode is not None:
                os.chmod(path, mode)
        except BaseException:
            path.unlink(missing_ok=True)
            raise
        return path
    tmp = path.with_name(f".{path.name}.{secrets.token_hex(8)}.tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_BINARY", 0), 0o600)
    try:
        with os.fdopen(fd, "wb") as file:
            file.write(data)
        try:
            existing = os.lstat(path)
        except FileNotFoundError:
            existing = None
        if mode is None:
            if existing and stat.S_ISREG(existing.st_mode):
                mode = stat.S_IMODE(existing.st_mode)
            else:
                mode = _umask_mode(path.parent)
        os.chmod(tmp, mode)
        os.replace(tmp, path)
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise
    return path


def _umask_mode(directory: Path) -> int:
    """Return the permissions the user's umask gives a new file without reading
    or changing the process umask."""
    probe = directory / f".{secrets.token_hex(8)}.mode"
    fd = os.open(probe, os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_BINARY", 0), 0o666)
    try:
        return stat.S_IMODE(os.fstat(fd).st_mode)
    finally:
        os.close(fd)
        probe.unlink()
