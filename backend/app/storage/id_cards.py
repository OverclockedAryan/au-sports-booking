"""Path rules for ID card photos on the private ``ID_CARD_STORAGE_DIR`` volume (ADR-006).

PostgreSQL stores only a path relative to that root, ``<2 hex>/<32 hex>.webp``: the 32 hex digits
are a fresh 128-bit random token and the folder is its first two digits, so a path is never
derived from a user id or name. ``ck_users_id_card_path_format`` enforces ``ID_CARD_PATH_PATTERN``
in the database, and ``resolve()`` checks it again and refuses any path that leaves the root before
a file is touched.

Files are written with mode ``0600`` and directories with ``0700``, owned by the app user
(``write_new_file()``). Nginx never serves this directory: only
``GET /api/v1/admin/users/{id}/id-card/{side}`` streams a photo, and only to ID approvers. The dev
seed's placeholder photos (#20) use ``write_new_file()``; re-encoding uploads (#35) and deleting
photos on request (#44) build on these rules.

Never log a storage path together with a user id or name.
"""

import os
import re
import secrets
from pathlib import Path
from typing import Final

# Same text as the regex in ck_users_id_card_path_format (users model and migration 0004).
ID_CARD_PATH_PATTERN: Final = r"^[0-9a-f]{2}/[0-9a-f]{32}\.webp$"

_PATH_RE: Final = re.compile(ID_CARD_PATH_PATTERN)

FILE_MODE: Final = 0o600
DIR_MODE: Final = 0o700


def new_relative_path() -> str:
    """Return a new random path for one photo, e.g. ``3f/3f9c...e1.webp``."""
    token = secrets.token_hex(16)
    return f"{token[:2]}/{token}.webp"


def is_valid_relative_path(rel_path: str) -> bool:
    """True if ``rel_path`` has the stored format: relative, random name, WebP only."""
    # fullmatch: "$" alone would also accept a trailing newline, which PostgreSQL's "~" rejects.
    return _PATH_RE.fullmatch(rel_path) is not None


def resolve(rel_path: str, root: Path) -> Path:
    """Return the absolute file path for ``rel_path`` under ``root``.

    Raises ``ValueError`` if the path does not have the stored format or resolves outside
    ``root`` (for example through a symlink). The message never contains the path.
    """
    if not is_valid_relative_path(rel_path):
        raise ValueError("Not a valid ID card path.")
    base = root.resolve()
    path = (base / rel_path).resolve()
    if not path.is_relative_to(base):
        raise ValueError("ID card path resolves outside the storage directory.")
    return path


def write_new_file(rel_path: str, root: Path, data: bytes) -> Path:
    """Write ``data`` to a new file for ``rel_path`` under ``root`` and return its absolute path.

    Creates ``root`` and the two-hex folder when missing (mode ``0700``) and the file with mode
    ``0600``. The file must not exist yet: a stored path is never overwritten, and ``O_EXCL`` also
    refuses a symlink in its place. Raises ``ValueError`` like ``resolve()`` and
    ``FileExistsError`` when the file exists. A partly written file is removed.
    """
    path = resolve(rel_path, root)  # checks the path before anything touches the disk
    root.mkdir(mode=DIR_MODE, parents=True, exist_ok=True)
    path.parent.mkdir(mode=DIR_MODE, exist_ok=True)
    # O_BINARY only exists (and matters) on Windows.
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_BINARY", 0)
    fd = os.open(path, flags, FILE_MODE)
    try:
        with os.fdopen(fd, "wb") as file:
            file.write(data)
    except BaseException:
        path.unlink(missing_ok=True)
        raise
    return path
