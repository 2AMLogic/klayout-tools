"""The ``klt economy --footprint-boundary``/``--footprint-select`` flag and
output contract (issue #10496): both of the issue's CLI examples, the usage
errors, a selector or boundary the report cannot resolve, and the text and
JSON output.

What the block measures lives in
``tests/test_economy_footprint_utilization.py``; the fixtures are shared
from ``helpers/economy_footprint_utilization_fixtures.py``.
"""

import json

import klayout.db as kdb
import pytest

from helpers.economy_footprint_utilization_fixtures import (
    MEMBER_NAMES,
    flags,
    rotated_array_layout,
    run_economy,
    single_leaf_layout,
)
from klayout_tools.cli import main

# --- the issue's examples ----------------------------------------------------


def test_cli_single_leaf_example(tmp_path, capsys):
    gds = single_leaf_layout(tmp_path / "probe.gds")
    rc, payload, _ = run_economy(
        capsys,
        gds,
        "--content-layers",
        "1/0",
        "--attribute",
        "--flatten-wrappers",
        *flags("LEAF[0]"),
    )
    assert rc == 0
    assert payload["utilization"] == 0.005
    assert payload["attribution"]["children"][0]["bbox_area_um2"] == 100.0
    result = payload["footprint_utilization"]
    assert (result["inside_area_um2"], result["outside_area_um2"]) == (100.0, 0.0)
    assert result["utilization"] == 0.25


def test_cli_rotated_wrapper_example(tmp_path, capsys):
    gds = rotated_array_layout(tmp_path / "nested.gds")
    rc, payload, _ = run_economy(capsys, gds, *flags(*MEMBER_NAMES[1:]))
    assert rc == 0
    assert payload["bbox_um"]["right"] == 23.0
    result = payload["footprint_utilization"]
    assert result["boundary_area_um2"] == 400.0
    assert result["selectors"] == MEMBER_NAMES[1:]
    assert result["utilization"] == 0.30
    keys = list(payload)
    assert keys.index("footprint_utilization") < keys.index("provenance")
    assert keys[-1] == "provenance"


def test_cli_exact_selector_distinguishes_literal_slash_from_hierarchy(
    tmp_path, capsys
):
    layout = kdb.Layout()
    layout.dbu = 0.001
    layer = layout.layer(1, 0)
    top = layout.create_cell("TOP")
    wrap = layout.create_cell("WRAP")
    top.insert(kdb.CellInstArray(wrap.cell_index(), kdb.Trans()))
    placements = [
        (wrap, "LEAF", "WRAP[0]/LEAF[0]", 1),
        (top, "WRAP[0]/LEAF", "WRAP[0]~1LEAF[0]", 4),
        (top, "WRAP[0]~1LEAF", "WRAP[0]~01LEAF[0]", 7),
    ]
    for parent, cell_name, _, x in placements:
        cell = layout.create_cell(cell_name)
        cell.shapes(layer).insert(kdb.Box(0, 0, 1000, 1000))
        parent.insert(kdb.CellInstArray(cell.cell_index(), kdb.Trans(x * 1000, 0)))
    gds = str(tmp_path / "path-names.gds")
    layout.write(gds)

    for _, cell_name, selector, x in placements:
        rc, payload, _ = run_economy(
            capsys, gds, *flags(selector, boundary="0,0,10,10")
        )
        assert rc == 0
        result = payload["footprint_utilization"]
        assert result["placement_count"] == 1
        assert result["union_area_um2"] == 1.0
        assert result["utilization"] == 0.01
        (row,) = result["placements"]
        assert (row["name"], row["cell"], row["bbox_um"]["left"]) == (
            selector,
            cell_name,
            x,
        )


def test_cli_boundary_accepts_signed_dbu_limits(tmp_path, capsys):
    gds = single_leaf_layout(tmp_path / "probe.gds")
    rc, payload, _ = run_economy(
        capsys,
        gds,
        "--footprint-boundary=-2147483.648,0,2147483.647,20",
        "--footprint-select",
        "LEAF[0]",
    )
    assert rc == 0
    result = payload["footprint_utilization"]
    assert result["boundary_area_um2"] == pytest.approx((2**32 - 1) * 0.001 * 20)
    assert result["inside_area_um2"] == 100.0


def test_cli_accepts_the_json_array_boundary(tmp_path, capsys):
    gds = single_leaf_layout(tmp_path / "probe.gds")
    rc, payload, _ = run_economy(
        capsys, gds, *flags("LEAF[0]", boundary="[0, 0, 20, 20]")
    )
    assert rc == 0
    assert payload["footprint_utilization"]["utilization"] == 0.25


# --- usage errors: exit 2, the standard envelope -----------------------------


@pytest.mark.parametrize(
    "extra, message",
    [
        (
            ("--footprint-boundary", "0,0,20,20"),
            "--footprint-boundary requires --footprint-select",
        ),
        (
            ("--footprint-select", "LEAF[0]"),
            "--footprint-select requires --footprint-boundary",
        ),
        (
            ("--footprint-boundary", "0,0,20,20", "--footprint-select", ""),
            "--footprint-select must name a placement",
        ),
        (
            ("--footprint-boundary", "0,0,20,20", "--footprint-select", "  "),
            "--footprint-select must name a placement",
        ),
        (
            ("--footprint-boundary", "0,0,0,20", "--footprint-select", "LEAF[0]"),
            "--footprint-boundary must have right > left and top > bottom, "
            "got [0.0, 0.0, 0.0, 20.0]",
        ),
        (
            ("--footprint-boundary", "0,0,20", "--footprint-select", "LEAF[0]"),
            "--footprint-boundary must be a JSON array of four numbers",
        ),
        (
            ("--footprint-boundary", "0,0,20,abc", "--footprint-select", "LEAF[0]"),
            "--footprint-boundary must be an inline JSON array of four numbers",
        ),
        (
            ("--footprint-boundary", "[0,0,20]", "--footprint-select", "LEAF[0]"),
            "--footprint-boundary must be a JSON array of four numbers",
        ),
    ],
)
def test_cli_usage_errors_exit_2(tmp_path, capsys, extra, message):
    gds = single_leaf_layout(tmp_path / "probe.gds")
    rc, payload, err = run_economy(capsys, gds, *extra)
    assert (rc, payload) == (2, None)
    assert message in json.loads(err)["error"]["message"]


# --- report errors: exit 1, nothing on stdout -------------------------------


def test_cli_unknown_selector_exits_1(tmp_path, capsys):
    gds = rotated_array_layout(tmp_path / "nested.gds")
    rc, payload, err = run_economy(capsys, gds, *flags("LEAF[9]"))
    assert (rc, payload) == (1, None)
    assert json.loads(err)["error"]["message"].startswith(
        "selector 'LEAF[9]' matches no placement under top cell 'TOP' "
        "(placement names: WRAP[0], WRAP[0]/LEAF[0], WRAP[0]/LEAF[1], "
        "WRAP[0]/LEAF[2])"
    )
    assert main(["economy", gds, "--top", "TOP", *flags("LEAF[9]")]) == 1
    assert "selector 'LEAF[9]' matches no placement" in capsys.readouterr().err


@pytest.mark.parametrize(
    "value, message",
    [
        ("NaN", "--footprint-boundary must be finite, got nan"),
        ("Infinity", "--footprint-boundary must be finite, got inf"),
        pytest.param(
            "9" * 350, "--footprint-boundary must be finite, got inf", id="integer"
        ),
        pytest.param(
            "1e350", "--footprint-boundary must be finite, got inf", id="exponent"
        ),
        (
            "1e+308",
            "--footprint-boundary [0.0, 0.0, 20.0, 1e+308] is too large to express "
            "in the layout's dbu",
        ),
        (
            "1000000000000.0",
            "--footprint-boundary [0.0, 0.0, 20.0, 1000000000000.0] is too large "
            "to express in the layout's dbu",
        ),
    ],
)
def test_cli_boundary_beyond_the_dbu_exits_1(tmp_path, capsys, value, message):
    gds = single_leaf_layout(tmp_path / "probe.gds")
    rc, payload, err = run_economy(
        capsys, gds, *flags("LEAF[0]", boundary=f"[0,0,20,{value}]")
    )
    assert (rc, payload) == (1, None)
    assert json.loads(err)["error"]["message"] == message


@pytest.mark.parametrize("value, shown", [("Infinity", "inf"), ("-Infinity", "-inf")])
@pytest.mark.parametrize("position", range(4))
def test_cli_infinite_boundary_edge_exits_1_in_every_position(
    tmp_path, capsys, position, value, shown
):
    """An infinity that also reverses the rectangle is still a non-finite edge,
    not the usage error a finite reversed rectangle is (#11240)."""
    edges = ["0", "0", "20", "20"]
    edges[position] = value
    gds = single_leaf_layout(tmp_path / "probe.gds")
    rc, payload, err = run_economy(
        capsys, gds, *flags("LEAF[0]", boundary=f"[{','.join(edges)}]")
    )
    assert (rc, payload) == (1, None)
    assert json.loads(err)["error"]["message"] == (
        f"--footprint-boundary must be finite, got {shown}"
    )


# --- output ------------------------------------------------------------------


def test_cli_text_lists_each_placement(tmp_path, capsys):
    gds = rotated_array_layout(tmp_path / "nested.gds")
    argv = ["economy", gds, "--top", "TOP", *flags(*MEMBER_NAMES[1:])]
    assert main(argv) == 0
    lines = capsys.readouterr().out.splitlines()
    start = next(
        i for i, line in enumerate(lines) if line.startswith("footprint_utilization:")
    )
    assert lines[start : start + 3] == [
        "footprint_utilization: 2 placement(s)  utilization=0.3000  "
        "inside=120.000 um2  outside=30.000 um2  union=150.000 um2  "
        "boundary=400.000 um2",
        "  WRAP[0]/LEAF[1]: (8, 5) - (18, 15)  inside=100.000 um2  outside=0.000 um2",
        "  WRAP[0]/LEAF[2]: (13, 5) - (23, 15)  inside=70.000 um2  outside=30.000 um2",
    ]


def test_cli_text_without_a_request_is_unchanged(tmp_path, capsys):
    gds = rotated_array_layout(tmp_path / "nested.gds")
    assert main(["economy", gds, "--top", "TOP"]) == 0
    assert "footprint_utilization" not in capsys.readouterr().out


def test_cli_deterministic(tmp_path, capsys):
    gds = rotated_array_layout(tmp_path / "nested.gds")
    argv = ["economy", gds, "--top", "TOP", *flags(*MEMBER_NAMES[1:])]
    outs = []
    for _ in range(2):
        assert main(argv + ["--format", "json"]) == 0
        outs.append(capsys.readouterr().out)
    assert outs[0] == outs[1]
