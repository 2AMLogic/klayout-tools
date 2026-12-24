"""Magic output from `klt rescale` is refused (issue #10742).

A Magic layout is one file per cell, and `klt rescale` stages its write in a
temporary directory and moves only the file `-o` names into place. A `.mag`
output therefore exited 0 holding one cell file whose `use` lines named cells
that were deleted with the staging directory. Writing every cell file would
not help: a Magic file does not store the database unit, so the copy could
not carry the target. These tests pin the refusal for every name that selects
KLayout's Magic writer, check that a refused run leaves the output directory
as it was, and keep Magic *input* rescaling into GDSII and OASIS.
"""

from __future__ import annotations

import json

import klayout.db as kdb
import pytest

from klayout_tools.cli import main
from klayout_tools.rescale import RescaleError, run_rescale

#: Every `-o` name here selects the `MAG` format in
#: `SaveLayoutOptions.set_format_from_filename`.
_MAGIC_NAMES = ["out.mag", "out.MAG", "out.mag.gz", "TOP.mag"]

_SEED = b"pre-existing output\x00\xff"
_SEED_SUB = b"an older SUB cell file\n"


def _hierarchy():
    """`TOP` holding a box and one placement of `SUB`, at 0.001 um."""
    layout = kdb.Layout()
    layout.dbu = 0.001
    top, sub = layout.create_cell("TOP"), layout.create_cell("SUB")
    layer = layout.layer(1, 0)
    top.shapes(layer).insert(kdb.Box(0, 0, 500, 500))
    sub.shapes(layer).insert(kdb.Box(0, 0, 1000, 1000))
    top.insert(kdb.CellInstArray(sub.cell_index(), kdb.Trans(5000, 0)))
    return layout


def _write_magic_input(directory):
    """The issue's reproduction input: `TOP.mag` and `SUB.mag` written by
    KLayout's own Magic writer. Returns the path of `TOP.mag`."""
    directory.mkdir()
    options = kdb.SaveLayoutOptions()
    options.format = "MAG"
    options.mag_lambda = 0.1
    options.mag_tech = "scmos"
    _hierarchy().write(str(directory / "TOP.mag"), options)
    assert sorted(path.name for path in directory.iterdir()) == ["SUB.mag", "TOP.mag"]
    return directory / "TOP.mag"


def _write_gds_input(directory):
    directory.mkdir()
    _hierarchy().write(str(directory / "in.gds"))
    return directory / "in.gds"


def _missing_input(directory):
    return directory / "absent.gds"


_INPUTS = {
    "magic_input": _write_magic_input,
    "gds_input": _write_gds_input,
    "missing_input": _missing_input,
}


def _output_dir(tmp_path, name, seeded):
    """An output directory, and the path `-o` names in it. When seeded it
    already holds a file at that path and a `SUB.mag` beside it."""
    directory = tmp_path / "out"
    directory.mkdir()
    if seeded:
        (directory / name).write_bytes(_SEED)
        (directory / "SUB.mag").write_bytes(_SEED_SUB)
    return directory, directory / name


def _contents(directory):
    """Every entry of `directory` by name: a file's bytes, `None` otherwise."""
    return {
        path.name: path.read_bytes() if path.is_file() else None
        for path in directory.iterdir()
    }


def _assert_names_the_alternatives(message):
    assert "Magic output is not supported" in message
    assert "GDSII" in message and "OASIS" in message


def _bboxes_um(path):
    """Each cell's bounding box in micrometres, and the layout's unit."""
    layout = kdb.Layout()
    layout.read(str(path))
    boxes = {}
    for cell in layout.each_cell():
        box = cell.dbbox()
        boxes[cell.name] = (box.left, box.bottom, box.right, box.top)
    return layout.dbu, boxes


# --- Library ------------------------------------------------------------------


@pytest.mark.parametrize("seeded", [False, True], ids=["fresh_dir", "seeded_dir"])
@pytest.mark.parametrize("source", sorted(_INPUTS))
@pytest.mark.parametrize("name", _MAGIC_NAMES)
def test_a_name_selecting_the_magic_writer_is_refused_and_nothing_changes(
    tmp_path, name, source, seeded
):
    """No file at `-o`, no staging directory left behind, and a seeded `-o`
    and `SUB.mag` keep their bytes. A GDSII input is refused the same way as
    the Magic one, which carries the `lambda` the Magic writer asks for, and
    so is an input that does not exist: the name is refused before the read."""
    source_path = _INPUTS[source](tmp_path / "src")
    directory, output = _output_dir(tmp_path, name, seeded)
    before = _contents(directory)

    with pytest.raises(RescaleError) as excinfo:
        run_rescale(str(source_path), str(output), target_dbu=0.001)

    _assert_names_the_alternatives(str(excinfo.value))
    assert str(output) in str(excinfo.value)
    assert _contents(directory) == before


@pytest.mark.parametrize("name", ["out.gds", "out.oas"])
def test_magic_input_is_rescaled_into_a_gdsii_or_oasis_output(tmp_path, name):
    """Only Magic *output* is refused. The reproduction input still rescales
    onto 0.002 um: both cells, at the same micrometre boxes."""
    source_path = _write_magic_input(tmp_path / "src")
    source_dbu, source_boxes = _bboxes_um(source_path)
    output = tmp_path / name

    report = run_rescale(str(source_path), str(output), target_dbu=0.002)

    assert (report["source_dbu_um"], report["factor"]) == (source_dbu, 2)
    assert (report["target_dbu_um"], report["cell_count"]) == (0.002, 2)
    dbu, boxes = _bboxes_um(output)
    assert dbu == pytest.approx(0.002, rel=1e-12, abs=0.0)
    assert sorted(boxes) == ["SUB", "TOP"]
    assert boxes == {
        cell: pytest.approx(box, rel=1e-12, abs=1e-12)
        for cell, box in source_boxes.items()
    }


# --- CLI ----------------------------------------------------------------------


@pytest.mark.parametrize("seeded", [False, True], ids=["fresh_dir", "seeded_dir"])
@pytest.mark.parametrize("name", _MAGIC_NAMES)
def test_cli_refusal_is_one_envelope_and_leaves_the_directory_alone(
    tmp_path, capfd, name, seeded
):
    """The regression from the issue: exit 1 instead of 0, empty stdout, and
    the whole of stderr -- native writer lines included -- is one envelope."""
    source_path = _write_magic_input(tmp_path / "src")
    directory, output = _output_dir(tmp_path, name, seeded)
    before = _contents(directory)

    code = main(
        [
            "rescale",
            str(source_path),
            "--dbu",
            "0.001",
            "-o",
            str(output),
            "--format",
            "json",
        ]
    )

    captured = capfd.readouterr()
    assert code == 1
    assert captured.out == ""
    envelope = json.loads(captured.err)
    assert envelope == {
        "schema_version": 1,
        "error": {"command": "rescale", "message": envelope["error"]["message"]},
    }
    _assert_names_the_alternatives(envelope["error"]["message"])
    assert _contents(directory) == before


@pytest.mark.parametrize("name", _MAGIC_NAMES)
def test_cli_text_refusal_is_one_line(tmp_path, capfd, name):
    source_path = _write_magic_input(tmp_path / "src")
    directory, output = _output_dir(tmp_path, name, True)
    before = _contents(directory)

    code = main(["rescale", str(source_path), "--dbu", "0.001", "-o", str(output)])

    captured = capfd.readouterr()
    assert code == 1
    assert captured.out == ""
    assert captured.err.startswith("klt rescale: Magic output is not supported")
    assert captured.err.endswith("\n") and captured.err.count("\n") == 1
    _assert_names_the_alternatives(captured.err)
    assert _contents(directory) == before


def test_cli_magic_input_to_gdsii_keeps_working(tmp_path, capfd):
    """`klt rescale src/TOP.mag --dbu 0.002 -o out.gds` on the reproduction
    input: exit 0, and the output holds `TOP` and `SUB` at 0.002 um."""
    source_path = _write_magic_input(tmp_path / "src")
    output = tmp_path / "out.gds"

    code = main(
        [
            "rescale",
            str(source_path),
            "--dbu",
            "0.002",
            "-o",
            str(output),
            "--format",
            "json",
        ]
    )

    assert code == 0
    report = json.loads(capfd.readouterr().out)
    assert (report["target_dbu_um"], report["factor"]) == (0.002, 2)
    assert report["cell_count"] == 2
    dbu, boxes = _bboxes_um(output)
    assert dbu == pytest.approx(0.002, rel=1e-12, abs=0.0)
    assert sorted(boxes) == ["SUB", "TOP"]
