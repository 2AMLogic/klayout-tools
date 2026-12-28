"""Tests for the ``klt inspect`` CLI surface (issue #9529): the shared JSON
envelope, the selector defaults, the ``--window`` spellings and the exit-code
contract of ``docs/cli/inspect.md``.

``tests/test_inspect.py`` covers what the report means.
"""

from __future__ import annotations

import json
import re

import pytest

from helpers.inspect_fixture import (
    build_fixture,
    build_off_grid_array_fixture,
    build_row_fixture,
    build_two_top_fixture,
)
from klayout_tools.cli import main
from klayout_tools.stream_inspect import DEFAULT_MAX_ITEMS, inspect_report


@pytest.fixture
def fixture(tmp_path) -> str:
    path = tmp_path / "fixture.gds"
    build_fixture(path)
    return str(path)


def _json(capsys, argv: list[str]) -> tuple[int, dict]:
    """Run ``klt <argv> --format json`` and parse the envelope's stream: stdout
    on success, stderr alone on failure."""
    code = main([*argv, "--format", "json"])
    captured = capsys.readouterr()
    if code == 0:
        assert captured.err == ""
        return code, json.loads(captured.out)
    assert captured.out == ""
    return code, json.loads(captured.err)


def test_cli_emits_the_library_report_in_the_shared_envelope(fixture, capsys):
    code, payload = _json(
        capsys, ["inspect", fixture, "--shapes", "--labels", "--instances"]
    )

    assert code == 0
    assert payload == inspect_report(fixture)
    assert payload["schema_version"] == 1


def test_cli_without_selectors_defaults_to_all_three_arrays(fixture, capsys):
    code, payload = _json(capsys, ["inspect", fixture])

    assert code == 0
    for plural, singular in (
        ("shapes", "shape"),
        ("labels", "label"),
        ("instances", "instance"),
    ):
        assert payload[f"{singular}_count"] > 0
        assert payload[plural]


def test_cli_reports_only_the_selected_kinds(fixture, capsys):
    code, payload = _json(capsys, ["inspect", fixture, "--instances"])

    assert code == 0
    assert "instances" in payload
    assert "shapes" not in payload
    assert "labels" not in payload
    assert "shape_count" not in payload
    assert "label_count" not in payload


def test_cli_layer_is_repeatable(fixture, capsys):
    code, payload = _json(
        capsys, ["inspect", fixture, "--layer", "11/0", "--layer", "12/0"]
    )

    assert code == 0
    assert payload["layers"] == [[11, 0], [12, 0]]
    assert (
        payload["shape_count"],
        payload["label_count"],
        payload["instance_count"],
    ) == (1, 2, 6)


def test_cli_window_accepts_the_tuple_and_the_json_spelling(fixture, capsys):
    _, tupled = _json(capsys, ["inspect", fixture, "--window", "0,0,5,5"])
    _, inline = _json(capsys, ["inspect", fixture, "--window", "[0, 0, 5, 5]"])

    assert tupled == inline
    assert tupled["window_um"] == [0.0, 0.0, 5.0, 5.0]
    assert tupled["shape_count"] == 2


def test_cli_flattened_cell_and_max_items_flags(fixture, capsys):
    code, payload = _json(
        capsys,
        [
            "inspect",
            fixture,
            "--cell",
            "MID",
            "--flattened",
            "--max-items",
            "1",
            "--shapes",
        ],
    )

    assert code == 0
    assert (payload["cell"], payload["flattened"]) == ("MID", True)
    assert (payload["max_items"], payload["truncated"]) == (1, True)
    assert (payload["shape_count"], len(payload["shapes"])) == (2, 1)


def test_cli_default_max_items_matches_the_library_default(fixture, capsys):
    _, payload = _json(capsys, ["inspect", fixture])

    assert payload["max_items"] == DEFAULT_MAX_ITEMS


@pytest.mark.parametrize(
    ("flags", "message"),
    [
        (["--cell", "NOPE"], "cell 'NOPE' not found"),
        (["--top", "NOPE"], "cell 'NOPE' not found"),
        (["--layer", "68"], "must be '<layer>/<datatype>'"),
        (["--layer", "68/99"], "layer 68/99 not found"),
        (["--window", "0,0,0,5"], "right > left"),
        (["--window", "0,0,5"], "four numbers"),
        (["--window", "a,b,c,d"], "--window must be"),
        (["--window", "0,0,0.0004,5"], "zero width"),
        (["--max-items", "-1"], "max_items must be >= 0"),
    ],
)
def test_cli_bad_selectors_exit_1_through_the_error_envelope(
    fixture, capsys, flags, message
):
    code, error = _json(capsys, ["inspect", fixture, *flags])

    assert code == 1
    assert error["schema_version"] == 1
    assert error["error"]["command"] == "inspect"
    assert message in error["error"]["message"]


def test_cli_missing_file_is_application_error(tmp_path, capsys):
    code, error = _json(capsys, ["inspect", str(tmp_path / "missing.gds")])

    assert code == 1
    assert "file not found" in error["error"]["message"]


def test_cli_array_with_a_one_element_axis_lists_its_real_axis_first(tmp_path, capsys):
    path = tmp_path / "row.gds"
    build_row_fixture(path)
    _, own = _json(capsys, ["inspect", str(path), "--instances"])
    _, flat = _json(capsys, ["inspect", str(path), "--instances", "--flattened"])

    (record,) = own["instances"]
    assert (record["columns"], record["column_pitch_um"]) == (3, [0.0, 2.0])
    assert (record["rows"], record["row_pitch_um"]) == (1, [0.0, 0.0])
    assert [entry["origin_um"] for entry in flat["instances"]] == [
        [0.0, 0.0],
        [0.0, 2.0],
        [0.0, 4.0],
    ]


def test_cli_top_selects_one_of_several_top_cells(tmp_path, capsys):
    path = tmp_path / "two.gds"
    build_two_top_fixture(path)

    code, error = _json(capsys, ["inspect", str(path)])
    assert code == 1
    assert "has 2 top cells" in error["error"]["message"]

    code, payload = _json(capsys, ["inspect", str(path), "--top", "TOP2"])
    assert code == 0
    assert payload["cell"] == "TOP2"


def test_cli_top_and_cell_together_is_a_usage_error(fixture):
    with pytest.raises(SystemExit) as exc_info:
        main(["inspect", fixture, "--top", "TOP", "--cell", "MID", "--format", "json"])
    assert exc_info.value.code == 2


def test_cli_text_format_reports_counts_and_tables(fixture, capsys):
    code = main(["inspect", fixture, "--flattened"])

    assert code == 0
    out = capsys.readouterr().out
    assert "cell: TOP\nflattened: yes\ndbu_um: 0.001\n" in out
    assert "shapes: 14\nlabels: 10\ninstances: 12\n" in out
    assert re.search(r"^layer\s+datatype\s+bbox_um\s*$", out, re.M)
    assert re.search(r"^\s+10\s+0\s+\(0, 0, 5, 5\)\s*$", out, re.M)
    assert re.search(r"^\s+11\s+0\s+VDD\s+2\s+2\s*$", out, re.M)
    assert re.search(
        r"^cell\s+origin_um\s+magnification\s+angle\s+reflect_x\s+mirror_y\s*$",
        out,
        re.M,
    )
    assert re.search(r"^MIRY\s+\(0, 20\)\s+1\s+180\s+yes\s+yes\s*$", out, re.M)


def test_cli_text_format_shows_selector_echoes_and_array_grids(fixture, capsys):
    code = main(
        [
            "inspect",
            fixture,
            "--instances",
            "--layer",
            "10/0",
            "--window",
            "0,0,100,100",
        ]
    )

    assert code == 0
    out = capsys.readouterr().out
    assert "layers: 10/0\n" in out
    assert "window_um: (0, 0, 100, 100)\n" in out
    assert "shapes:" not in out
    assert re.search(
        r"^cell\s+origin_um\s+.*\s+columns\s+column_pitch_um\s+rows\s+row_pitch_um\s*$",
        out,
        re.M,
    )
    assert re.search(
        r"^LEAF\s+\(30, 0\)\s+1\s+0\s+no\s+no\s+2\s+\(0, 5\)\s+3\s+\(3, 0\)\s*$",
        out,
        re.M,
    )
    assert not re.search(r"^EMPTY\b", out, re.M), "an empty child has no box to touch"


def test_cli_keeps_klayout_reader_warnings_off_the_json_stdout(tmp_path, capfd):
    """KLayout writes a reader's ``Warning:`` lines straight to file
    descriptor 1, where only a descriptor-level capture sees them. Ahead of
    the envelope stdout would not be one JSON document, so they are sent to
    stderr."""
    path = tmp_path / "off_grid.gds"
    build_off_grid_array_fixture(path)

    code = main(["inspect", str(path), "--instances", "--format", "json"])
    captured = capfd.readouterr()

    assert code == 0
    payload = json.loads(captured.out)
    assert (payload["cell"], payload["instance_count"]) == ("TOP", 2)
    assert "Off-grid AREF column vector" in captured.err


def test_cli_text_format_prints_no_table_for_an_empty_array(fixture, capsys):
    code = main(["inspect", fixture, "--cell", "EMPTY", "--instances"])

    assert code == 0
    out = capsys.readouterr().out
    assert "instances: 0\n" in out
    assert "origin_um" not in out


def test_cli_text_format_notes_a_truncated_report(fixture, capsys):
    code = main(["inspect", fixture, "--max-items", "1"])

    assert code == 0
    out = capsys.readouterr().out
    assert "shapes: 3\n" in out
    assert "(output truncated at --max-items 1; see JSON counts)\n" in out
