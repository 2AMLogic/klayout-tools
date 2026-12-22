"""``klayout_tools.render_output.clear_owned_files`` (issue #9381).

The helper clears the PNGs an earlier ``klt render`` wrote into an output
directory. It runs before every render, so it must never raise: a directory it
cannot list, or a file it cannot remove, is skipped rather than failing the
render. The two ``except OSError`` arms are the ones nothing else reaches --
``test_render*.py`` only exercise the happy path through ``render_report``.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from klayout_tools.render_output import clear_owned_files

OWNED = ("1_0.png", "-1_5.png", "235_250.png", "overview.png")
FOREIGN = ("notes.txt", "1_0.jpg", "layer_1_0.png", "overview.png.bak", "1_0_extra.png")


def _touch(directory: Path, *names: str) -> None:
    for name in names:
        (directory / name).write_bytes(b"x")


def test_removes_owned_pngs_and_leaves_everything_else(tmp_path):
    _touch(tmp_path, *OWNED, *FOREIGN)

    clear_owned_files(str(tmp_path))

    assert sorted(p.name for p in tmp_path.iterdir()) == sorted(FOREIGN)


def test_an_empty_directory_is_a_noop(tmp_path):
    clear_owned_files(str(tmp_path))

    assert list(tmp_path.iterdir()) == []


@pytest.mark.parametrize("kind", ["missing", "regular_file"])
def test_an_unlistable_output_dir_returns_without_raising(tmp_path, kind):
    # ``os.listdir`` raises FileNotFoundError / NotADirectoryError (both
    # OSError): the helper treats "nothing to clear" as success.
    target = tmp_path / "out"
    if kind == "regular_file":
        target.write_bytes(b"x")

    clear_owned_files(str(target))

    assert target.exists() is (kind == "regular_file")


def test_an_unremovable_owned_name_is_skipped_not_fatal(tmp_path):
    # A *directory* named like an owned PNG matches the filename pattern but
    # ``os.remove`` refuses it (IsADirectoryError / PermissionError, both
    # OSError). It must not stop the sweep: the removable owned files and the
    # foreign file are handled as usual around it.
    stuck = tmp_path / "overview.png"
    stuck.mkdir()
    _touch(tmp_path, "1_0.png", "2_0.png", "notes.txt")

    clear_owned_files(str(tmp_path))

    assert stuck.is_dir()
    assert sorted(p.name for p in tmp_path.iterdir()) == ["notes.txt", "overview.png"]
