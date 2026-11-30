"""Writing files so that a failed write never leaves half of one behind.

``open(path, "w")`` empties the file before the first byte of the new content
is written. A full disk, an exceeded quota, a file-size limit or Ctrl-C after
that point left an AGENTS.md cut off partway through, with the hand-written
sections that `--merge` exists to protect gone. So the new content is written
to a temporary file in the same directory, flushed to disk, and moved over
the original in one rename: the file is either the old version or the new
one, never a mixture.

Writing goes through a symlink, as ``open(path, "w")`` did: the link's target
is replaced and the link stays. A hard link to the old file keeps the old
content, which is what any rename-based writer does.
"""

from __future__ import annotations

import errno
import os
import stat
import tempfile
from typing import Iterable, List

__all__ = ["Staged", "commit", "discard", "stage", "write_atomic"]

#: Suffix of the temporary files, so a leftover one (from a machine that lost
#: power mid-write) says what made it.
TEMP_SUFFIX = ".agentsmith-tmp"


class Staged:
    """New content written beside ``path``, waiting to replace it."""

    __slots__ = ("path", "real", "temp")

    def __init__(self, path: str, real: str, temp: str) -> None:
        self.path = path
        self.real = real
        self.temp = temp


def stage(path: str, text: str) -> Staged:
    """Write ``text`` (as UTF-8, newlines untouched) to a temporary file
    beside ``path``. Raises OSError, leaving nothing behind, if that fails."""
    real = os.path.realpath(path)
    directory = os.path.dirname(real)
    descriptor, temp = tempfile.mkstemp(
        prefix=".%s." % os.path.basename(real), suffix=TEMP_SUFFIX, dir=directory
    )
    try:
        with os.fdopen(descriptor, "wb") as handle:
            _write_all(handle, text.encode("utf-8"))
            handle.flush()
            _fsync(handle.fileno())
        os.chmod(temp, _mode_for(real))
    except BaseException:
        _remove(temp)
        raise
    return Staged(path, real, temp)


def commit(staged: Staged) -> None:
    """Move the staged content over its file in one rename."""
    os.replace(staged.temp, staged.real)


def discard(staged: Iterable[Staged]) -> None:
    """Remove staged temporary files that will not be committed."""
    for item in staged:
        _remove(item.temp)


def write_atomic(path: str, text: str) -> None:
    """Replace ``path`` with ``text`` completely, or not at all."""
    staged = stage(path, text)
    try:
        commit(staged)
    except BaseException:
        discard([staged])
        raise


def make_directories(directory: str) -> List[str]:
    """Create ``directory`` and any missing parents; return those created,
    deepest last, so a caller that gives up can remove exactly those."""
    missing: List[str] = []
    current = os.path.abspath(directory)
    while not os.path.isdir(current):
        missing.append(current)
        parent = os.path.dirname(current)
        if parent == current:
            break
        current = parent
    created: List[str] = []
    for path in reversed(missing):
        os.mkdir(path)
        created.append(path)
    return created


def remove_directories(created: List[str]) -> None:
    """Undo :func:`make_directories`, keeping any directory no longer empty."""
    for path in reversed(created):
        try:
            os.rmdir(path)
        except OSError:
            pass


def _write_all(handle, data: bytes) -> None:
    # A separate function so a test can make the write fail partway through.
    handle.write(data)


def _fsync(descriptor: int) -> None:
    try:
        os.fsync(descriptor)
    except OSError as exc:
        # Some filesystems cannot sync a file; the rename is still atomic.
        if exc.errno not in (errno.EINVAL, getattr(errno, "ENOTSUP", -1)):
            raise


def _mode_for(real: str) -> int:
    """The existing file's permission bits, or what a new file gets."""
    try:
        return stat.S_IMODE(os.stat(real).st_mode)
    except OSError:
        umask = os.umask(0)
        os.umask(umask)
        return 0o666 & ~umask


def _remove(path: str) -> None:
    try:
        os.unlink(path)
    except OSError:
        pass
