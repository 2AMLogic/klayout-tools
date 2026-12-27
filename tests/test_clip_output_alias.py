"""``klt clip`` refuses an output that names its input (issue #10882).

``klt clip`` writes a window, or one cell's subtree, of a stream out as a new
stream. With ``-o`` naming the input it wrote that stream over the input and
exited ``0``, and the original layout was gone. The verb now makes the check
``klt cut`` and ``klt fill`` make (issue #10764): the output name is followed
to the file it denotes and refused, before the input is read, when that file
is the input.

A name in other letter case is the input only on a file system that ignores
case, so it has its own test, skipped elsewhere.
"""

from __future__ import annotations

import json
import os
from pathlib import Path

import klayout.db as kdb
import pytest

from helpers.output_alias import ALIAS_KINDS, aliased_output, spelled, tree
from klayout_tools.cli import main
from klayout_tools.clip import ClipError, run_clip

DBU = 0.001
METAL = (1, 0)
REGION = (0.0, 0.0, 1.0, 1.0)
MESSAGE = (
    "--output must differ from the input: klt clip writes a new stream, "
    "it never edits the input in place"
)
MODES = ["region", "cell"]
#: ``-o`` spellings that are the input file: those the shared helper knows,
#: and the input's bare name relative to the working directory.
KINDS = ["relative", *ALIAS_KINDS]
#: The one cell of the output stream and its bounding box, per mode.
EXPECTED = {
    "region": ("CLIP", kdb.Box(0, 0, 1000, 1000)),
    "cell": ("SUB", kdb.Box(0, 0, 10000, 10000)),
}


def _build_fixture(path) -> None:
    """``TOP``, a 10 um square that instantiates ``SUB``, a 10 um square."""
    layout = kdb.Layout()
    layout.dbu = DBU
    metal = layout.layer(*METAL)
    sub = layout.create_cell("SUB")
    sub.shapes(metal).insert(kdb.Box(0, 0, 10000, 10000))
    top = layout.create_cell("TOP")
    top.shapes(metal).insert(kdb.Box(0, 0, 10000, 10000))
    top.insert(kdb.CellInstArray(sub.cell_index(), kdb.Trans()))
    layout.write(str(path))


def _clip(fixture: Path, output: str, mode: str) -> dict:
    if mode == "region":
        return run_clip(str(fixture), output, region_um=REGION)
    return run_clip(str(fixture), output, cell="SUB")


def _mode_args(mode: str) -> list[str]:
    if mode == "region":
        return ["--region", "[0, 0, 1, 1]"]
    return ["--cell", "SUB"]


def _aliased_output(src: Path, kind: str, monkeypatch) -> str:
    if kind == "relative":
        monkeypatch.chdir(src.parent)
        return src.name
    return aliased_output(src, kind, monkeypatch)


def _assert_clipped(path: Path, mode: str) -> None:
    name, bbox = EXPECTED[mode]
    layout = kdb.Layout()
    layout.read(str(path))
    assert [cell.name for cell in layout.each_cell()] == [name]
    assert layout.top_cell().bbox() == bbox


# --- run_clip ---------------------------------------------------------------


@pytest.mark.parametrize("mode", MODES)
@pytest.mark.parametrize("kind", KINDS)
def test_an_output_naming_the_input_is_refused_before_writing(
    tmp_path, monkeypatch, kind, mode
):
    """Every spelling the shared writer follows to the input file."""
    fixture = tmp_path / "in.gds"
    _build_fixture(fixture)
    output = _aliased_output(fixture, kind, monkeypatch)
    before = tree(tmp_path)

    with pytest.raises(ClipError) as exc_info:
        _clip(fixture, output, mode)

    assert str(exc_info.value) == MESSAGE
    assert tree(tmp_path) == before


def test_a_missing_input_still_cannot_be_its_own_output(tmp_path):
    """The refusal comes before the read, so it does not need the input."""
    missing = tmp_path / "missing.gds"

    with pytest.raises(ClipError) as exc_info:
        run_clip(str(missing), str(missing), cell="SUB")

    assert str(exc_info.value) == MESSAGE
    assert list(tmp_path.iterdir()) == []


@pytest.mark.parametrize("mode", MODES)
@pytest.mark.parametrize("kind", ["home", "url", "url_absolute"])
def test_a_separate_output_under_a_resolved_spelling_is_written(
    tmp_path, monkeypatch, kind, mode
):
    fixture = tmp_path / "in.gds"
    _build_fixture(fixture)
    before = fixture.read_bytes()

    _clip(fixture, spelled(tmp_path, "out.gds", kind, monkeypatch), mode)

    _assert_clipped(tmp_path / "out.gds", mode)
    assert fixture.read_bytes() == before
    assert sorted(os.listdir(tmp_path)) == ["in.gds", "out.gds"]


@pytest.mark.parametrize("mode", MODES)
def test_a_separate_output_path_still_writes_the_stream(tmp_path, mode):
    """A new file, and an existing one that is not the input."""
    fixture = tmp_path / "in.gds"
    _build_fixture(fixture)
    before = fixture.read_bytes()
    taken = tmp_path / "taken.gds"
    taken.write_bytes(b"an earlier output")

    _clip(fixture, str(taken), mode)
    _assert_clipped(taken, mode)
    _clip(fixture, str(tmp_path / "new.gds"), mode)
    _assert_clipped(tmp_path / "new.gds", mode)
    assert fixture.read_bytes() == before


# --- klt clip ---------------------------------------------------------------


@pytest.mark.parametrize("mode", MODES)
@pytest.mark.parametrize("kind", KINDS)
def test_cli_output_naming_the_input_is_one_error_envelope(
    tmp_path, capsys, monkeypatch, kind, mode
):
    """Exit 1, one envelope on stderr, and not a byte of the input changed."""
    fixture = tmp_path / "in.gds"
    _build_fixture(fixture)
    output = _aliased_output(fixture, kind, monkeypatch)
    before = tree(tmp_path)

    exit_code = main(
        ["clip", str(fixture), *_mode_args(mode), "-o", output, "--format", "json"]
    )

    assert exit_code == 1
    captured = capsys.readouterr()
    assert captured.out == ""
    envelope = json.loads(captured.err)
    assert envelope["schema_version"] == 1
    assert envelope["error"]["command"] == "clip"
    assert envelope["error"]["message"] == MESSAGE
    assert tree(tmp_path) == before


def test_cli_output_naming_the_input_is_an_error_in_text_too(tmp_path, capsys):
    fixture = tmp_path / "in.gds"
    _build_fixture(fixture)
    before = fixture.read_bytes()

    exit_code = main(["clip", str(fixture), "--cell", "SUB", "-o", str(fixture)])

    assert exit_code == 1
    captured = capsys.readouterr()
    assert captured.out == ""
    assert captured.err == f"klt clip: {MESSAGE}\n"
    assert fixture.read_bytes() == before


@pytest.mark.parametrize(
    ("output_name", "error"),
    [("in.gds", MESSAGE), ("out.gds", "exceeds the layout grid range")],
)
def test_cli_off_grid_region_preserves_existing_files(
    tmp_path, capsys, output_name, error
):
    fixture = tmp_path / "in.gds"
    _build_fixture(fixture)
    (tmp_path / "out.gds").write_bytes(b"previous output")
    before = tree(tmp_path)

    code = main(
        [
            "clip",
            str(fixture),
            "--region",
            "[0,0,1e7,1]",
            "-o",
            str(tmp_path / output_name),
            "--format",
            "json",
        ]
    )

    assert code == 1
    captured = capsys.readouterr()
    assert captured.out == ""
    assert error in json.loads(captured.err)["error"]["message"]
    assert tree(tmp_path) == before


@pytest.mark.parametrize("mode", MODES)
def test_cli_output_in_other_letter_case_is_one_error_envelope(
    case_insensitive_fs, capsys, mode
):
    fixture = case_insensitive_fs / "in.gds"
    _build_fixture(fixture)
    before = fixture.read_bytes()

    exit_code = main(
        [
            "clip",
            str(fixture),
            *_mode_args(mode),
            "-o",
            str(fixture.with_name("IN.GDS")),
            "--format",
            "json",
        ]
    )

    assert exit_code == 1
    captured = capsys.readouterr()
    assert captured.out == ""
    envelope = json.loads(captured.err)
    assert envelope["error"]["command"] == "clip"
    assert envelope["error"]["message"] == MESSAGE
    assert fixture.read_bytes() == before
