"""Tests for the `klt rescale` CLI (issue #10340); the library is in
`tests/test_rescale.py`. The fixture is described in
`tests/helpers/rescale_fixture.py`.
"""

from __future__ import annotations

import json

import klayout.db as kdb
import pytest

from helpers.rescale_fixture import (
    OASIS_SPAN_LIMIT,
    SOURCE_DBU,
    TARGET_DBU,
    TOO_WIDE,
    box_corners,
    build_box_fixture,
    build_fixture,
    build_odd_fixture,
    on_axis,
    read,
)
from klayout_tools.cli import main


def _rescale_args(fixture, out_path, *extra):
    return ["rescale", str(fixture), "--dbu", "0.001", "-o", str(out_path), *extra]


def test_cli_writes_the_copy_and_reports_json(tmp_path, capsys):
    fixture, out_path = tmp_path / "fixture.gds", tmp_path / "rescaled.gds"
    build_fixture(fixture)

    exit_code = main(_rescale_args(fixture, out_path, "--format", "json"))

    assert exit_code == 0 and out_path.exists()
    assert json.loads(capsys.readouterr().out) == {
        "schema_version": 1,
        "file": str(fixture),
        "output": str(out_path),
        "source_dbu_um": SOURCE_DBU,
        "target_dbu_um": TARGET_DBU,
        "factor": 2,
        "cell_count": 2,
    }


def test_cli_text_output_states_the_units_and_the_factor(tmp_path, capsys):
    fixture, out_path = tmp_path / "fixture.gds", tmp_path / "rescaled.gds"
    build_fixture(fixture)

    assert main(_rescale_args(fixture, out_path)) == 0

    out = capsys.readouterr().out
    assert "source_dbu_um: 0.0005" in out
    assert "target_dbu_um: 0.001" in out
    assert "factor: 2" in out


def test_cli_rescaled_stream_reports_the_target_unit_to_klt_cells(tmp_path, capsys):
    """The acceptance criterion end to end: `klt cells` reports the source at
    0.0005 um and the copy at 0.001 um, same cells, same micrometre boxes."""
    fixture, out_path = tmp_path / "fixture.gds", tmp_path / "rescaled.gds"
    build_fixture(fixture)
    assert main(_rescale_args(fixture, out_path)) == 0

    cells = {}
    for name, path in (("source", fixture), ("copy", out_path)):
        capsys.readouterr()
        assert main(["cells", str(path), "--format", "json"]) == 0
        report = json.loads(capsys.readouterr().out)
        cells[name] = (
            report["dbu_um"],
            [(cell["name"], cell["bbox_um"]) for cell in report["cells"]],
        )

    assert cells["source"][0] == SOURCE_DBU
    assert cells["copy"][0] == TARGET_DBU
    assert cells["source"][1] == cells["copy"][1]


@pytest.mark.parametrize("oasis", [False, True], ids=["gds", "oas"])
def test_cli_reads_either_stream_format(tmp_path, capsys, oasis):
    fixture = tmp_path / ("fixture.oas" if oasis else "fixture.gds")
    out_path = tmp_path / "rescaled.gds"
    build_fixture(fixture, oasis=oasis)

    exit_code = main(_rescale_args(fixture, out_path, "--format", "json"))

    assert exit_code == 0
    assert read(out_path).dbu == TARGET_DBU
    assert json.loads(capsys.readouterr().out)["factor"] == 2


def test_cli_lossy_rescale_is_an_error_envelope_without_an_output_file(
    tmp_path, capsys
):
    fixture, out_path = tmp_path / "fixture.gds", tmp_path / "rescaled.gds"
    build_odd_fixture(fixture, "path_width")

    exit_code = main(_rescale_args(fixture, out_path, "--format", "json"))

    assert exit_code == 1
    captured = capsys.readouterr()
    assert captured.out == ""
    error = json.loads(captured.err)["error"]
    assert error["command"] == "rescale"
    assert "code" not in error
    assert error["message"] == (
        f"'{fixture}' cannot be rescaled onto dbu=0.001: a path on layer 68/20 "
        "in cell 'TOP' carries path width 11 dbu, which is not a multiple of "
        "the factor 2 -- rescaling would round it, so the request is refused "
        "and no output is written"
    )
    assert not out_path.exists()


def test_cli_refuses_a_box_grid_beyond_the_grid_check_limit(tmp_path, capsys):
    fixture, out_path = tmp_path / "box.gds", tmp_path / "rescaled.gds"
    layout = kdb.Layout()
    layout.dbu = SOURCE_DBU
    top = layout.create_cell("TOP")
    top.shapes(layout.layer(1, 0)).insert(kdb.Box(0, 0, 100, 100))
    layout.write(str(fixture))
    out_path.write_bytes(b"existing output")
    factor = 2**31

    exit_code = main(
        [
            "rescale",
            str(fixture),
            "--dbu",
            str(SOURCE_DBU * factor),
            "-o",
            str(out_path),
            "--format",
            "json",
        ]
    )

    assert exit_code == 1
    captured = capsys.readouterr()
    assert captured.out == ""
    error = json.loads(captured.err)["error"]
    assert error["command"] == "rescale"
    assert error["message"] == (
        f"'{fixture}' cannot check vertices on layer 1/0 in cell 'TOP': "
        f"factor {factor} exceeds the maximum grid spacing of {factor - 1} dbu"
    )
    assert out_path.read_bytes() == b"existing output"


@pytest.mark.parametrize(
    ("dbu", "words"),
    [
        ("0.00075", "is not an exact integer multiple of"),
        ("0.00025", "is finer still"),
    ],
)
def test_cli_a_target_the_source_unit_does_not_divide_is_an_application_error(
    tmp_path, capsys, dbu, words
):
    fixture, out_path = tmp_path / "fixture.gds", tmp_path / "rescaled.gds"
    build_fixture(fixture)

    assert main(["rescale", str(fixture), "--dbu", dbu, "-o", str(out_path)]) == 1

    captured = capsys.readouterr()
    assert captured.out == "" and captured.err.startswith("klt rescale: ")
    assert words in captured.err
    assert not out_path.exists()


@pytest.mark.parametrize("dbu", ["abc", "0", "-0.001", "nan", "inf"])
def test_cli_a_dbu_that_is_not_a_positive_number_is_an_application_error(
    tmp_path, capsys, dbu
):
    fixture, out_path = tmp_path / "fixture.gds", tmp_path / "rescaled.gds"
    build_fixture(fixture)

    assert main(["rescale", str(fixture), "--dbu", dbu, "-o", str(out_path)]) == 1

    captured = capsys.readouterr()
    assert captured.out == "" and captured.err.startswith("klt rescale: --dbu must be")
    assert repr(dbu) in captured.err
    assert not out_path.exists()


def test_cli_output_equal_to_the_input_is_refused(tmp_path, capsys):
    fixture = tmp_path / "fixture.gds"
    build_fixture(fixture)
    original = fixture.read_bytes()

    assert main(_rescale_args(fixture, fixture, "--format", "json")) == 1

    captured = capsys.readouterr()
    assert captured.out == ""
    assert "--output must differ from the input" in captured.err
    assert fixture.read_bytes() == original


@pytest.mark.parametrize("kind", ["missing", "not_a_stream"])
def test_cli_unreadable_input_is_an_application_error(tmp_path, capsys, kind):
    fixture, out_path = tmp_path / "fixture.gds", tmp_path / "rescaled.gds"
    if kind == "not_a_stream":
        fixture.write_text("this is not a layout stream\n" * 4)

    assert main(_rescale_args(fixture, out_path)) == 1

    captured = capsys.readouterr()
    assert captured.out == "" and captured.err.startswith("klt rescale: ")
    assert not out_path.exists()


@pytest.mark.parametrize("axis", ["x", "y"])
@pytest.mark.parametrize("extension", [".oas", ".oas.gz"])
@pytest.mark.parametrize("existing_output", [False, True], ids=["new", "existing"])
def test_cli_oas_copy_of_a_too_wide_cell_is_an_error_envelope(
    tmp_path, capsys, axis, extension, existing_output
):
    """The report's rectangle: exit 1, one error envelope on stderr naming the
    cell, nothing on stdout, no output, an existing one byte-identical
    (issue #10534)."""
    fixture, out_path = tmp_path / "wide.gds", tmp_path / f"copy{extension}"
    build_box_fixture(fixture, on_axis(TOO_WIDE["report_box"][0], axis))
    if existing_output:
        out_path.write_bytes(b"earlier output")

    exit_code = main(_rescale_args(fixture, out_path, "--format", "json"))

    assert exit_code == 1
    captured = capsys.readouterr()
    assert captured.out == ""
    assert json.loads(captured.err) == {
        "schema_version": 1,
        "error": {
            "command": "rescale",
            "message": (
                f"cell 'TOP' layer 66/20 shape[0] makes the OASIS {axis} span "
                f"{TOO_WIDE['report_box'][1]} database units (maximum "
                f"{OASIS_SPAN_LIMIT}, including the cell origin), so the request "
                "is refused and no output is written"
            ),
        },
    }
    if existing_output:
        assert out_path.read_bytes() == b"earlier output"
    else:
        assert not out_path.exists()


def test_cli_oas_refusal_in_text_output_names_the_cell(tmp_path, capsys):
    fixture, out_path = tmp_path / "wide.gds", tmp_path / "copy.oas"
    build_box_fixture(fixture, on_axis(TOO_WIDE["box_at_int32_min"][0], "y"))

    assert main(_rescale_args(fixture, out_path)) == 1

    captured = capsys.readouterr()
    assert captured.out == ""
    assert captured.err == (
        "klt rescale: cell 'TOP' layer 66/20 shape[0] makes the OASIS y span "
        f"{2**31} database units (maximum {OASIS_SPAN_LIMIT}, including the cell "
        "origin), so the request is refused and no output is written\n"
    )
    assert not out_path.exists()


def test_cli_the_same_stream_is_copied_to_gds2(tmp_path, capsys):
    """GDS2 carries what OASIS cannot: the refused stream is copied exactly."""
    fixture, out_path = tmp_path / "wide.gds", tmp_path / "copy.gds"
    box = on_axis(TOO_WIDE["report_box"][0], "x")
    build_box_fixture(fixture, box)

    assert main(_rescale_args(fixture, out_path, "--format", "json")) == 0

    assert json.loads(capsys.readouterr().out)["factor"] == 1
    assert box_corners(out_path) == [(box.left, box.bottom, box.right, box.top)]


@pytest.mark.parametrize(
    "argv",
    [
        ["fixture.gds", "-o", "out.gds"],  # no --dbu
        ["fixture.gds", "--dbu", "0.001"],  # no -o/--output
        ["--dbu", "0.001", "-o", "out.gds"],  # no input file
    ],
)
def test_cli_usage_errors_exit_2(argv):
    with pytest.raises(SystemExit) as exc_info:
        main(["rescale", *argv])
    assert exc_info.value.code == 2
