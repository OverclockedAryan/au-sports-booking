"""Reading, writing and deleting ID card files under the private storage root (#35, used by #36)."""

import os
import stat
import sys
from pathlib import Path

import pytest

from app.storage.id_cards import (
    delete_id_card,
    ensure_storage_dir,
    is_valid_relative_path,
    open_id_card,
    read_id_card,
    write_id_card,
)

POSIX_ONLY = pytest.mark.skipif(sys.platform == "win32", reason="POSIX file modes")


def test_write_then_read_round_trip(tmp_path: Path) -> None:
    rel = write_id_card(b"webp-bytes", tmp_path)
    assert is_valid_relative_path(rel)
    assert read_id_card(rel, tmp_path) == b"webp-bytes"
    with open_id_card(rel, tmp_path) as handle:
        assert handle.read() == b"webp-bytes"
    assert (tmp_path / rel).is_file()


def test_every_write_gets_a_new_random_name(tmp_path: Path) -> None:
    paths = {write_id_card(b"x", tmp_path) for _ in range(20)}
    assert len(paths) == 20


def test_no_temp_files_are_left_behind(tmp_path: Path) -> None:
    write_id_card(b"x", tmp_path)
    assert [p.name for p in tmp_path.rglob("*") if p.is_file() and p.suffix != ".webp"] == []


@POSIX_ONLY
def test_modes_are_private(tmp_path: Path) -> None:
    root = tmp_path / "cards"
    ensure_storage_dir(root)
    rel = write_id_card(b"x", root)
    assert stat.S_IMODE((root / rel).stat().st_mode) == 0o600
    assert stat.S_IMODE((root / rel).parent.stat().st_mode) == 0o700


@pytest.mark.parametrize(
    "bad",
    ["../../etc/passwd", "/etc/passwd", "../x.webp", "C:/Windows/win.ini", "", "..", "a/b/c.webp"],
)
def test_open_refuses_traversal_and_absolute_paths(tmp_path: Path, bad: str) -> None:
    secret = tmp_path.parent / "secret.txt"
    secret.write_text("secret")
    root = tmp_path / "root"
    root.mkdir()
    for call in (open_id_card, read_id_card):
        with pytest.raises(ValueError, match="valid ID card path"):
            call(bad, root)


def test_open_refuses_a_symlink_that_leaves_the_root(tmp_path: Path) -> None:
    root = tmp_path / "root"
    root.mkdir()
    outside = tmp_path / "outside"
    outside.mkdir()
    token = "ab" + "0" * 30
    (outside / f"{token}.webp").write_bytes(b"outside")
    try:
        os.symlink(outside, root / "ab", target_is_directory=True)
    except OSError:
        pytest.skip("symlinks are not available")
    with pytest.raises(ValueError, match="outside"):
        read_id_card(f"ab/{token}.webp", root)


def test_missing_file(tmp_path: Path) -> None:
    with pytest.raises(FileNotFoundError):
        read_id_card("ab/" + "0" * 32 + ".webp", tmp_path)


def test_delete_removes_the_file_and_is_best_effort(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    rel = write_id_card(b"x", tmp_path)
    assert delete_id_card(rel, tmp_path) is True
    assert not (tmp_path / rel).exists()
    assert delete_id_card(rel, tmp_path) is False  # already gone: no error
    with caplog.at_level("WARNING"):
        assert delete_id_card("../../etc/passwd", tmp_path) is False  # never raises
    assert caplog.records
    assert all("etc/passwd" in str(r.__dict__.get("id_card_path")) for r in caplog.records)


def test_delete_failure_is_logged_not_raised(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    rel = write_id_card(b"x", tmp_path)

    def boom(self: Path, missing_ok: bool = False) -> None:
        raise PermissionError("denied")

    monkeypatch.setattr(Path, "unlink", boom)
    with caplog.at_level("WARNING"):
        assert delete_id_card(rel, tmp_path) is False
    assert any(r.__dict__.get("id_card_path") == rel for r in caplog.records)


def test_ensure_storage_dir_creates_and_checks(tmp_path: Path) -> None:
    root = tmp_path / "a" / "b"
    ensure_storage_dir(root)
    assert root.is_dir()
    assert list(root.iterdir()) == []  # the probe file is removed


def test_ensure_storage_dir_refuses_a_file(tmp_path: Path) -> None:
    blocker = tmp_path / "file"
    blocker.write_text("x")
    with pytest.raises(RuntimeError, match="ID_CARD_STORAGE_DIR"):
        ensure_storage_dir(blocker / "sub")


def test_a_failed_move_into_place_leaves_no_temp_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def fail(src: object, dst: object) -> None:
        raise OSError("disk full")

    monkeypatch.setattr(os, "replace", fail)
    with pytest.raises(OSError, match="disk full"):
        write_id_card(b"x", tmp_path)
    assert [p for p in tmp_path.rglob("*") if p.is_file()] == []


def test_a_file_where_the_folder_should_be_is_an_error_not_a_misplaced_write(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    token = "ab" + "0" * 30
    monkeypatch.setattr("app.storage.id_cards.secrets.token_hex", lambda n: token)
    (tmp_path / "ab").write_bytes(b"not a folder")

    with pytest.raises(OSError):
        write_id_card(b"x", tmp_path)
    assert (tmp_path / "ab").read_bytes() == b"not a folder"


def test_an_existing_temp_file_is_never_reused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    token = "cd" + "1" * 30
    monkeypatch.setattr("app.storage.id_cards.secrets.token_hex", lambda n: token)
    (tmp_path / "cd").mkdir()
    planted = tmp_path / "cd" / f".{token}.tmp"
    planted.write_bytes(b"planted")

    with pytest.raises(FileExistsError):
        write_id_card(b"x", tmp_path)
    assert planted.read_bytes() == b"planted"  # O_EXCL: not truncated, not followed


@pytest.mark.parametrize("bad", ["3f/" + "0" * 32 + ".webp\n", "3f/" + "0" * 32 + ".webp\x00"])
def test_delete_refuses_a_path_with_a_trailing_control_character(
    tmp_path: Path, bad: str, caplog: pytest.LogCaptureFixture
) -> None:
    with caplog.at_level("WARNING"):
        assert delete_id_card(bad, tmp_path) is False
    assert any(r.__dict__.get("error_type") == "ValueError" for r in caplog.records)


def test_ensure_storage_dir_error_names_the_root_but_not_the_os_message(tmp_path: Path) -> None:
    blocker = tmp_path / "file"
    blocker.write_text("x")
    with pytest.raises(RuntimeError) as excinfo:
        ensure_storage_dir(blocker)
    message = str(excinfo.value)
    assert blocker.as_posix() in message
    assert "Errno" not in message
