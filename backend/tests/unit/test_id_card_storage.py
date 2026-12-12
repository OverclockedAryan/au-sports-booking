"""ID card storage path rules: random relative WebP paths that never leave the root (#19)."""

import os
import re
from pathlib import Path

import pytest

from app.storage.id_cards import (
    ID_CARD_PATH_PATTERN,
    is_valid_relative_path,
    new_relative_path,
    resolve,
)

TOKEN = "3f9c" + "0" * 26 + "e1"
VALID = f"3f/{TOKEN}.webp"

INVALID_PATHS = [
    "",
    # Traversal
    "..",
    "../x.webp",
    f"../{VALID}",
    f"3f/../{TOKEN}.webp",
    f"3f/../../{TOKEN}.webp",
    "3f/../../../etc/passwd",
    # Absolute
    "/etc/passwd",
    f"/{VALID}",
    f"C:/{VALID}",
    f"C:\\{VALID}",
    f"\\\\server\\share\\{VALID}",
    # Other extensions and shapes
    "ab/cd.png",
    f"3f/{TOKEN}.png",
    f"3f/{TOKEN}.jpg",
    f"3f/{TOKEN}.webp.png",
    f"3f/{TOKEN}.png.webp",
    f"3f/{TOKEN}.WEBP",
    f"3f/{TOKEN.upper()}.webp",
    f"3f/{TOKEN[:-1]}.webp",
    f"3f/{TOKEN}0.webp",
    f"3/{TOKEN}.webp",
    f"3f0/{TOKEN}.webp",
    f"{TOKEN}.webp",
    f"3f/3f/{TOKEN}.webp",
    f"3f\\{TOKEN}.webp",
    f"./3f/{TOKEN}.webp",
    f"3f//{TOKEN}.webp",
    f" {VALID}",
    f"{VALID} ",
    f"{VALID}\n",
    f"{VALID}\x00",
]


def _symlink(link: Path, target: Path, *, target_is_directory: bool = False) -> None:
    """Create a symlink, or skip where the OS does not allow it (e.g. Windows without rights)."""
    try:
        os.symlink(target, link, target_is_directory=target_is_directory)
    except (OSError, NotImplementedError) as exc:
        pytest.skip(f"cannot create symlinks here: {exc}")


# --- new_relative_path ----------------------------------------------------------------------


def test_new_relative_path_matches_the_stored_format() -> None:
    path = new_relative_path()

    assert re.fullmatch(ID_CARD_PATH_PATTERN, path)
    assert is_valid_relative_path(path)
    folder, name = path.split("/")
    assert name == f"{name[:32]}.webp"
    assert folder == name[:2]


def test_new_relative_path_is_unique() -> None:
    paths = {new_relative_path() for _ in range(1000)}

    assert len(paths) == 1000
    assert all(is_valid_relative_path(path) for path in paths)


# --- resolve --------------------------------------------------------------------------------


def test_resolve_returns_the_file_under_the_root(tmp_path: Path) -> None:
    resolved = resolve(VALID, tmp_path)

    assert resolved == tmp_path.resolve() / "3f" / f"{TOKEN}.webp"
    assert resolved.is_absolute()


def test_resolve_does_not_need_the_file_to_exist(tmp_path: Path) -> None:
    root = tmp_path / "id-cards"

    assert resolve(VALID, root) == root.resolve() / "3f" / f"{TOKEN}.webp"


@pytest.mark.parametrize("rel_path", INVALID_PATHS)
def test_resolve_rejects_paths_outside_the_format(tmp_path: Path, rel_path: str) -> None:
    assert not is_valid_relative_path(rel_path)
    with pytest.raises(ValueError, match="Not a valid ID card path") as excinfo:
        resolve(rel_path, tmp_path)
    if rel_path.strip():
        assert rel_path.strip() not in str(excinfo.value)


def test_resolve_rejects_a_folder_symlink_that_points_outside_the_root(tmp_path: Path) -> None:
    root = tmp_path / "id-cards"
    outside = tmp_path / "outside"
    root.mkdir()
    outside.mkdir()
    _symlink(root / "3f", outside, target_is_directory=True)

    with pytest.raises(ValueError, match="outside the storage directory"):
        resolve(VALID, root)


def test_resolve_rejects_a_file_symlink_that_points_outside_the_root(tmp_path: Path) -> None:
    root = tmp_path / "id-cards"
    outside = tmp_path / "outside"
    (root / "3f").mkdir(parents=True)
    outside.mkdir()
    secret = outside / "secret.webp"
    secret.write_bytes(b"not an ID card")
    _symlink(root / "3f" / f"{TOKEN}.webp", secret)

    with pytest.raises(ValueError, match="outside the storage directory"):
        resolve(VALID, root)


def test_resolve_accepts_a_root_that_is_itself_a_symlink(tmp_path: Path) -> None:
    real_root = tmp_path / "volume"
    real_root.mkdir()
    root = tmp_path / "id-cards"
    _symlink(root, real_root, target_is_directory=True)

    assert resolve(VALID, root) == real_root.resolve() / "3f" / f"{TOKEN}.webp"
