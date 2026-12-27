"""Tests for the `run_cut` library function (issue #9567); the CLI is in
`tests/test_cut_cli.py`. The fixture is described in
`tests/helpers/cut_fixture.py`.
"""

from __future__ import annotations

import os

import pytest

from helpers.cut_fixture import (
    CUT,
    DBU,
    LABEL,
    OTHER_LAYER,
    OUTSIDE,
    WINDOW,
    build_fixture,
    build_multi_top_fixture,
    build_rail_fixture,
    geometry,
    instances,
    labels,
    read,
)
from helpers.output_alias import ALIAS_KINDS, aliased_output, spelled, tree
from klayout_tools._provenance import cell_geometry_digest
from klayout_tools.components import run_components_report
from klayout_tools.cut import CutError, run_cut
from klayout_tools.layout_diff import diff_report
from klayout_tools.stream_inspect import inspect_report


def _flattened(path):
    """`(shape_count, instance_count)` of TOP's subtree on the cut layer."""
    report = inspect_report(
        str(path), cell="TOP", layers=[CUT], flattened=True, labels=False
    )
    return report["shape_count"], report["instance_count"]


# --- Box rule ---------------------------------------------------------------


def test_box_rule_removes_every_touching_shape_of_one_layer_whole(tmp_path):
    fixture, out_path = tmp_path / "fixture.gds", tmp_path / "cut.gds"
    build_fixture(fixture)

    report = run_cut(
        str(fixture), str(out_path), layers=[CUT], cell="CHILD", box_um=WINDOW
    )

    assert report == {
        "schema_version": 1,
        "file": str(fixture),
        "output": str(out_path),
        "top": None,
        "cell": "CHILD",
        "layers": [[71, 20]],
        "box_um": [10.0, 10.0, 20.0, 20.0],
        "dbu_um": DBU,
        "cell_count": 3,
        "rules": [{"layer": [71, 20], "removed": 4}],
        "removed_total": 4,
    }
    out = read(out_path)
    # The inside box, the straddling polygon (whole, not trimmed), the path
    # and the boundary-touching box are gone; the outside box is kept.
    assert geometry(out, "CHILD") == [OUTSIDE]
    assert labels(out, "CHILD") == ["M1LBL"]  # a label on the cut layer stays
    assert len(geometry(out, "CHILD", OTHER_LAYER)) == 1  # same place, other layer
    assert out.dbu == DBU


def test_inspect_window_on_the_input_previews_what_cut_removes(tmp_path):
    """`--remove-box` selects exactly the records `klt inspect --window`
    lists: same bounding-box rule, same cell frame."""
    fixture, out_path = tmp_path / "fixture.gds", tmp_path / "cut.gds"
    build_fixture(fixture)

    def in_window(path):
        report = inspect_report(
            str(path), cell="CHILD", layers=[CUT], window_um=WINDOW, labels=False
        )
        return [entry["bbox_um"] for entry in report["shapes"]]

    assert len(in_window(fixture)) == 4
    run_cut(str(fixture), str(out_path), layers=[CUT], cell="CHILD", box_um=WINDOW)
    assert in_window(out_path) == []


def test_only_the_named_cell_differs_from_the_input(tmp_path):
    fixture, out_path = tmp_path / "fixture.gds", tmp_path / "cut.gds"
    build_fixture(fixture)
    run_cut(str(fixture), str(out_path), layers=[CUT], cell="CHILD", box_um=WINDOW)

    diff = diff_report(str(fixture), str(out_path))
    assert diff["dbu_equal"]
    assert diff["a"]["cell_count"] == diff["b"]["cell_count"] == 3
    assert diff["cells_only_in_a"] == diff["cells_only_in_b"] == []
    assert [entry["cell"] for entry in diff["differences"]] == ["CHILD"]
    (layer,) = diff["differences"][0]["layers"]
    assert (layer["layer"], layer["datatype"]) == CUT
    assert (layer["only_in_a_count"], layer["only_in_b_count"]) == (4, 0)
    instances_diff = diff["differences"][0]["instances"]
    assert (instances_diff["only_in_a_count"], instances_diff["only_in_b_count"]) == (
        0,
        0,
    )
    # A cell no rule named keeps its geometry digest.
    assert cell_geometry_digest(str(fixture), "OTHER") == cell_geometry_digest(
        str(out_path), "OTHER"
    )


def test_cut_in_a_non_top_cell_reaches_every_instance_and_keeps_instances(tmp_path):
    fixture, out_path = tmp_path / "fixture.gds", tmp_path / "cut.gds"
    build_fixture(fixture)

    # TOP's own 3 + CHILD's 5 under each of its 3 placements (one plain, two
    # array elements) + OTHER's 1.
    assert _flattened(fixture) == (19, 4)
    run_cut(str(fixture), str(out_path), layers=[CUT], cell="CHILD", box_um=WINDOW)
    assert _flattened(out_path) == (7, 4)
    assert instances(read(out_path)) == instances(read(fixture))


# --- Layer rule and the frame it is measured in -----------------------------


def test_layer_rule_without_a_box_removes_the_whole_layer_of_the_cell(tmp_path):
    fixture, out_path = tmp_path / "fixture.gds", tmp_path / "cut.gds"
    build_fixture(fixture)

    report = run_cut(
        str(fixture), str(out_path), layers=[CUT, OTHER_LAYER], cell="CHILD"
    )

    assert report["box_um"] is None
    assert report["removed_total"] == 6
    assert report["rules"] == [
        {"layer": [71, 20], "removed": 5},
        {"layer": [68, 20], "removed": 1},
    ]
    out = read(out_path)
    assert geometry(out, "CHILD") == [] and labels(out, "CHILD") == ["M1LBL"]
    assert geometry(out, "CHILD", OTHER_LAYER) == []
    assert geometry(out, "TOP") == geometry(read(fixture), "TOP")


def test_a_rule_that_matches_nothing_is_reported_not_an_error(tmp_path):
    fixture, out_path = tmp_path / "fixture.gds", tmp_path / "cut.gds"
    build_fixture(fixture)

    report = run_cut(
        str(fixture), str(out_path), layers=[LABEL, CUT], cell="CHILD", box_um=WINDOW
    )

    assert report["rules"] == [
        {"layer": [71, 5], "removed": 0},  # a text-only layer: labels never go
        {"layer": [71, 20], "removed": 4},
    ]
    assert report["removed_total"] == 4


def test_duplicate_layers_are_one_rule(tmp_path):
    fixture, out_path = tmp_path / "fixture.gds", tmp_path / "cut.gds"
    build_fixture(fixture)

    report = run_cut(
        str(fixture),
        str(out_path),
        layers=[CUT, LABEL, CUT],
        cell="CHILD",
        box_um=WINDOW,
    )

    assert report["layers"] == [[71, 20], [71, 5]]
    assert report["removed_total"] == 4


def test_without_a_cell_the_top_cells_own_frame_is_used(tmp_path):
    fixture, out_path = tmp_path / "fixture.gds", tmp_path / "cut.gds"
    build_fixture(fixture)

    report = run_cut(
        str(fixture), str(out_path), layers=[CUT], box_um=(4.0, -1.0, 6.0, 2.0)
    )

    assert (report["top"], report["cell"], report["removed_total"]) == ("TOP", "TOP", 2)
    out = read(out_path)
    assert geometry(out, "TOP") == [("box", 10000, 0, 20000, 1000)]
    # Shapes inside instances are not reached from the top cell's frame.
    assert geometry(out, "CHILD") == geometry(read(fixture), "CHILD")


def test_explicit_top_scopes_the_removal_among_several_top_cells(tmp_path):
    fixture, out_path = tmp_path / "multi_top.gds", tmp_path / "cut.gds"
    build_multi_top_fixture(fixture)

    report = run_cut(str(fixture), str(out_path), layers=[CUT], top="TOP2")

    assert (report["top"], report["cell"]) == ("TOP2", "TOP2")
    out = read(out_path)
    assert len(geometry(out, "TOP1")) == 1 and geometry(out, "TOP2") == []


# --- The negative control ---------------------------------------------------


def test_cutting_a_rail_piece_severs_the_conductor(tmp_path):
    """The committed-control use case: the rail is one conductor before the
    cut and two pieces after, so a connectivity check on the copy fails
    where the committed layout passes."""
    fixture, out_path = tmp_path / "rail.gds", tmp_path / "cut.gds"
    build_rail_fixture(fixture)
    conductors = [{"name": "m4", "layer": list(CUT)}]

    before = run_components_report(str(fixture), conductors)
    assert before["component_count"] == 1
    report = run_cut(
        str(fixture), str(out_path), layers=[CUT], box_um=(6.0, -1.0, 9.0, 2.0)
    )
    assert report["removed_total"] == 1
    assert run_components_report(str(out_path), conductors)["component_count"] == 2


# --- Refusals ---------------------------------------------------------------


def test_nothing_removed_is_an_error_and_writes_no_output(tmp_path):
    fixture, out_path = tmp_path / "fixture.gds", tmp_path / "cut.gds"
    build_fixture(fixture)
    before = fixture.read_bytes()

    with pytest.raises(CutError, match="nothing removed") as exc_info:
        run_cut(
            str(fixture),
            str(out_path),
            layers=[CUT],
            cell="CHILD",
            box_um=(50.0, 50.0, 60.0, 60.0),
        )

    assert exc_info.value.code == "nothing_removed"
    assert not out_path.exists() and fixture.read_bytes() == before


@pytest.mark.parametrize(
    ("kwargs", "message"),
    [
        ({"layers": [], "cell": "CHILD"}, "at least one --remove-layer"),
        ({"layers": [(71, 20)], "cell": "NOPE"}, "cell 'NOPE' not found"),
        (
            {"layers": [(71, 20)], "cell": "CHILD", "top": "NOPE"},
            "cell 'NOPE' not found",
        ),
        ({"layers": [(99, 99)], "cell": "CHILD"}, "layer 99/99 not found"),
        (
            {"layers": [(71, 20)], "cell": "CHILD", "box_um": (5.0, 5.0, 5.0, 9.0)},
            "right > left",
        ),
        (
            {
                "layers": [(71, 20)],
                "cell": "CHILD",
                "box_um": (0.0, 0.0, 0.0000001, 5.0),
            },
            "zero width",
        ),
    ],
)
def test_bad_requests_are_refused_before_writing(tmp_path, kwargs, message):
    fixture, out_path = tmp_path / "fixture.gds", tmp_path / "cut.gds"
    build_fixture(fixture)

    with pytest.raises(CutError, match=message) as exc_info:
        run_cut(str(fixture), str(out_path), **kwargs)

    assert exc_info.value.code is None and not out_path.exists()


def test_ambiguous_top_cell_without_top_or_cell_errors(tmp_path):
    fixture, out_path = tmp_path / "multi_top.gds", tmp_path / "cut.gds"
    build_multi_top_fixture(fixture)

    with pytest.raises(CutError, match="has 2 top cells"):
        run_cut(str(fixture), str(out_path), layers=[CUT])


# --- The input is never the output (issue #10764) ----------------------------


@pytest.mark.parametrize("kind", ALIAS_KINDS)
def test_an_output_naming_the_input_is_refused_before_writing(
    tmp_path, monkeypatch, kind
):
    """Every spelling the shared writer follows to the input file."""
    fixture = tmp_path / "fixture.gds"
    build_fixture(fixture)
    output = aliased_output(fixture, kind, monkeypatch)
    before = tree(tmp_path)

    with pytest.raises(CutError, match="must differ from the input"):
        run_cut(str(fixture), output, layers=[CUT], cell="CHILD")

    assert tree(tmp_path) == before


@pytest.mark.parametrize("kind", ["home", "url", "url_absolute"])
def test_a_separate_output_under_a_resolved_spelling_is_written(
    tmp_path, monkeypatch, kind
):
    fixture = tmp_path / "fixture.gds"
    build_fixture(fixture)
    before = fixture.read_bytes()

    report = run_cut(
        str(fixture),
        spelled(tmp_path, "cut.gds", kind, monkeypatch),
        layers=[CUT],
    )

    assert report["removed_total"] == 3
    assert fixture.read_bytes() == before
    assert sorted(os.listdir(tmp_path)) == ["cut.gds", "fixture.gds"]


@pytest.mark.parametrize("part", ["name", "directory"])
def test_an_output_in_other_letter_case_is_refused(case_insensitive_fs, part):
    design = case_insensitive_fs / "Design"
    design.mkdir()
    fixture = design / "fixture.gds"
    build_fixture(fixture)
    if part == "name":
        output = design / "FIXTURE.GDS"
    else:
        output = case_insensitive_fs / "DESIGN" / fixture.name
    before = tree(case_insensitive_fs)

    with pytest.raises(CutError, match="must differ from the input"):
        run_cut(str(fixture), str(output), layers=[CUT], cell="CHILD")

    assert tree(case_insensitive_fs) == before


def test_a_new_output_under_a_directory_in_other_letter_case_is_written(
    case_insensitive_fs,
):
    design = case_insensitive_fs / "Design"
    design.mkdir()
    fixture = design / "fixture.gds"
    build_fixture(fixture)
    before = fixture.read_bytes()

    report = run_cut(
        str(fixture),
        str(case_insensitive_fs / "DESIGN" / "cut.gds"),
        layers=[CUT],
    )

    assert report["removed_total"] == 3
    assert fixture.read_bytes() == before
    assert sorted(os.listdir(design)) == ["cut.gds", "fixture.gds"]


# --- Stream fidelity --------------------------------------------------------


def test_input_is_untouched_and_output_is_deterministic(tmp_path):
    fixture = tmp_path / "fixture.gds"
    build_fixture(fixture)
    before = fixture.read_bytes()
    out_a, out_b = tmp_path / "a.gds", tmp_path / "b.gds"

    run_cut(str(fixture), str(out_a), layers=[CUT], cell="CHILD", box_um=WINDOW)
    run_cut(str(fixture), str(out_b), layers=[CUT], cell="CHILD", box_um=WINDOW)

    assert fixture.read_bytes() == before
    assert out_a.read_bytes() == out_b.read_bytes()


def test_oasis_input_is_cut_like_gds_input(tmp_path):
    gds, oasis = tmp_path / "fixture.gds", tmp_path / "fixture.oas"
    build_fixture(gds)
    build_fixture(oasis, oasis=True)
    assert oasis.read_bytes().startswith(b"%SEMI-OASIS")
    out_gds, out_oasis = tmp_path / "from_gds.gds", tmp_path / "from_oasis.gds"

    kwargs = {"layers": [CUT], "cell": "CHILD", "box_um": WINDOW}
    run_cut(str(gds), str(out_gds), **kwargs)
    run_cut(str(oasis), str(out_oasis), **kwargs)

    assert diff_report(str(out_gds), str(out_oasis))["equivalent"]
