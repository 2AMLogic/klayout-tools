"""The ``klt render`` CLI side of ``--exclude-cells`` / ``--exclude-datatypes``
(issue #9381): repeatable flags, clean exit-1 refusals through the standard
error envelope, the text format, and composition with ``--layers``/``--bbox``.
What the flags do to the images is ``test_render_exclude.py``.
"""

from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

from helpers.render_fixtures import png_rows, um_ink, write_fill_design
from klayout_tools.cli import main


def _cli(tmp_path, *args: str) -> int:
    return main(
        ["render", str(tmp_path / "design.gds"), "-o", str(tmp_path / "out"), *args]
    )


def _report(capsys) -> dict:
    return json.loads(capsys.readouterr().out)


def _ink(report: dict, image: str) -> int:
    """Non-canvas pixels in the 20 x 20 patch centered on the die."""
    rows = png_rows(Path(report["output_dir"]) / image)
    return um_ink(rows, report["actual_extent"])


def test_cli_flags_are_repeatable_and_echoed(tmp_path, capsys):
    write_fill_design(tmp_path)

    assert (
        _cli(
            tmp_path,
            "--exclude-cells",
            "*_FILL",
            "--exclude-cells",
            "FILL_UNIT",
            "--exclude-cells",
            "*_FILL",
            "--exclude-datatypes",
            "4",
            "--exclude-datatypes",
            "5, 4",
            "--format",
            "json",
        )
        == 0
    )
    data = _report(capsys)
    assert data["exclude_cells"] == ["*_FILL", "FILL_UNIT"]  # as given, repeats dropped
    assert data["exclude_datatypes"] == [4, 5]
    assert _ink(data, "67_20.png") == 0
    assert _ink(data, "1_4.png") == 0


@pytest.mark.parametrize("value", ["x", "-1", "4,", "4.0", ""])
def test_cli_bad_datatype_exits_one(tmp_path, capsys, value):
    write_fill_design(tmp_path)

    assert _cli(tmp_path, "--exclude-datatypes", value) == 1
    captured = capsys.readouterr()
    assert captured.out == ""
    assert "klt render: --exclude-datatypes" in captured.err
    # The value is refused before anything is created or written.
    assert not (tmp_path / "out").exists()


def test_cli_bad_datatype_emits_the_json_error_envelope(tmp_path, capsys):
    write_fill_design(tmp_path)

    assert _cli(tmp_path, "--exclude-datatypes", "four", "--format", "json") == 1
    captured = capsys.readouterr()
    assert captured.out == ""
    envelope = json.loads(captured.err)
    assert envelope["schema_version"] == 1
    assert envelope["error"]["command"] == "render"
    assert "--exclude-datatypes" in envelope["error"]["message"]


@pytest.mark.parametrize("value", ["", "   "])
def test_cli_blank_cell_glob_exits_one(tmp_path, capsys, value):
    write_fill_design(tmp_path)

    assert _cli(tmp_path, "--exclude-cells", value) == 1
    captured = capsys.readouterr()
    assert captured.out == ""
    assert "klt render: --exclude-cells" in captured.err
    assert not (tmp_path / "out").exists()


def test_cli_excluding_the_top_cell_exits_one(tmp_path, capsys):
    write_fill_design(tmp_path)

    assert _cli(tmp_path, "--top", "TOP", "--exclude-cells", "*") == 1
    captured = capsys.readouterr()
    assert captured.out == ""
    assert "top cell 'TOP'" in captured.err


def test_cli_text_format_prints_the_exclusions_only_when_given(tmp_path, capsys):
    write_fill_design(tmp_path)

    assert _cli(tmp_path) == 0
    assert "exclude_" not in capsys.readouterr().out

    assert (
        _cli(tmp_path, "--exclude-cells", "*_FILL", "--exclude-datatypes", "4,5") == 0
    )
    out = capsys.readouterr().out
    assert "exclude_cells: *_FILL\n" in out
    assert "exclude_datatypes: 4,5\n" in out


def test_cli_exclusions_compose_with_layers_and_bbox(tmp_path, capsys):
    write_fill_design(tmp_path)

    assert (
        _cli(
            tmp_path,
            "--exclude-cells",
            "METAL1_FILL",
            "--layers",
            "[[67, 20]]",
            "--bbox",
            "4,4,6,6",
            "--format",
            "json",
        )
        == 0
    )
    data = _report(capsys)
    assert data["requested_layers"] == [[67, 20]]
    assert data["requested_bbox"] == {
        "left": 4.0,
        "bottom": 4.0,
        "right": 6.0,
        "top": 6.0,
    }
    assert data["exclude_cells"] == ["METAL1_FILL"]
    assert sorted(os.listdir(tmp_path / "out")) == ["67_20.png", "overview.png"]
    assert _ink(data, "67_20.png") == 0
    assert _ink(data, "overview.png") == 0
