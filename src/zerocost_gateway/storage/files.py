"""Filesystem checks for the protected storage database (M07.2; POSIX only).

These checks refuse unsafe paths and never repair them: no ``chmod`` and no
replacement of existing files.

- **Path:** the configured path must be absolute, canonical (no symlink anywhere,
  including parents), end in ``.sqlite3`` (which ``.gitignore`` ignores) and differ from
  the quota database and its sidecars.
- **Directory:** a real directory owned by the gateway user, not accessible to group or
  others. Only the final directory is created (mode 0700), and only if it is missing.
- **Database and sidecars:** the database file and the SQLite sidecars (``-wal``,
  ``-shm``, ``-journal``) must be regular files owned by the gateway user with mode 0600
  or stricter. A new database file is created exclusively with mode 0600 and
  ``O_NOFOLLOW``.

- **Parents:** every ancestor directory must be owned by root or the gateway user and
  must not be writable by group or others unless it is sticky (like ``/tmp``). Otherwise
  another user could rename or replace the storage directory between checks.

The checks reduce accidental exposure. They assume a trusted operating-system account and
trusted parent directories. They cannot stop root or another process running as the same
user, which can race the checks (lstat, then open) or read the files directly. They do not
cover backups or filesystem snapshots.
"""

import os
import stat
from pathlib import Path

from zerocost_gateway.storage.errors import StorageUnavailableError

SIDECARS = ("-wal", "-shm", "-journal")


def _canonical(path_text: str) -> str:
    if not isinstance(path_text, str) or not path_text or "\x00" in path_text:
        raise StorageUnavailableError("unsafe_path")
    if not os.path.isabs(path_text) or os.path.normpath(path_text) != path_text:
        raise StorageUnavailableError("unsafe_path")
    if not path_text.endswith(".sqlite3"):
        raise StorageUnavailableError("unsafe_path")
    parent = os.path.dirname(path_text)
    if os.path.lexists(parent) and os.path.realpath(parent) != parent:
        raise StorageUnavailableError("unsafe_path")  # a symlink in the directory chain
    return path_text


def _related(path_text: str) -> set[str]:
    resolved = os.path.realpath(path_text)
    return {resolved, *(resolved + suffix for suffix in SIDECARS)}


def check_path(path_text: str, *, quota_database: str | None = None) -> str:
    """Validate the configured path without touching the filesystem."""
    path = _canonical(path_text)
    if quota_database and _related(path) & _related(os.path.abspath(quota_database)):
        raise StorageUnavailableError("path_collision")
    return path


def _check_owned_private(info, *, directory: bool):
    kind = stat.S_ISDIR(info.st_mode) if directory else stat.S_ISREG(info.st_mode)
    if not kind:
        raise StorageUnavailableError("unsafe_path")
    if info.st_uid != os.geteuid():
        raise StorageUnavailableError("unsafe_permissions")
    if stat.S_IMODE(info.st_mode) & 0o077:
        raise StorageUnavailableError("unsafe_permissions")


def check_ancestors(directory: Path):
    """No ancestor may let another non-root user rename or replace the storage directory."""
    uid = os.geteuid()
    for ancestor in directory.parents:
        info = os.lstat(ancestor)
        if stat.S_ISLNK(info.st_mode) or not stat.S_ISDIR(info.st_mode):
            raise StorageUnavailableError("unsafe_path")
        if info.st_uid not in (0, uid):
            raise StorageUnavailableError("unsafe_permissions")
        if info.st_mode & 0o022 and not info.st_mode & stat.S_ISVTX:
            raise StorageUnavailableError("unsafe_permissions")


def check_existing(path: str):
    """The database and any sidecar must be safe; a symlink is never followed."""
    for candidate in (path, *(path + suffix for suffix in SIDECARS)):
        try:
            info = os.lstat(candidate)
        except FileNotFoundError:
            continue
        except OSError:
            raise StorageUnavailableError("unsafe_path") from None
        if stat.S_ISLNK(info.st_mode):
            raise StorageUnavailableError("unsafe_path")
        _check_owned_private(info, directory=False)


def check_open_only(path_text: str, *, quota_database: str | None = None) -> str:
    """Validate an existing database for read-only opening; never creates or repairs.

    The same rules as ``prepare`` (canonical path, safe ancestors, private owned directory,
    private owned database and sidecars, no symlink), without any filesystem change.
    """
    if os.name != "posix" or not hasattr(os, "O_NOFOLLOW"):
        raise StorageUnavailableError("platform")
    path = check_path(path_text, quota_database=quota_database)
    directory = Path(path).parent
    try:
        check_ancestors(directory)
        info = os.lstat(directory)
        if stat.S_ISLNK(info.st_mode):
            raise StorageUnavailableError("unsafe_path")
        _check_owned_private(info, directory=True)
        check_existing(path)
        if not os.path.isfile(path):
            raise StorageUnavailableError("database")
    except StorageUnavailableError:
        raise
    except FileNotFoundError:
        raise StorageUnavailableError("database") from None
    except OSError:
        raise StorageUnavailableError("unsafe_path") from None
    return path


def prepare(path_text: str, *, quota_database: str | None = None) -> str:
    """Make the database path usable, refusing (never repairing) anything unsafe."""
    if os.name != "posix" or not hasattr(os, "O_NOFOLLOW"):
        raise StorageUnavailableError("platform")
    path = check_path(path_text, quota_database=quota_database)
    directory = Path(path).parent
    try:
        check_ancestors(directory)
        if not os.path.lexists(directory):
            if not directory.parent.is_dir() or directory.parent.is_symlink():
                raise StorageUnavailableError("unsafe_path")
            os.mkdir(directory, 0o700)
        info = os.lstat(directory)
        if stat.S_ISLNK(info.st_mode):
            raise StorageUnavailableError("unsafe_path")
        _check_owned_private(info, directory=True)
        check_existing(path)
        if not os.path.lexists(path):
            try:
                fd = os.open(path, os.O_RDWR | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
                os.close(fd)
            except FileExistsError:
                pass  # created concurrently; validated below
            check_existing(path)
    except StorageUnavailableError:
        raise
    except OSError:
        raise StorageUnavailableError("unsafe_path") from None
    return path
