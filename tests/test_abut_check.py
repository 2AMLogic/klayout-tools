"""`klt abut-check`: the pairwise abutment DRC matrix (issue #12141)."""

from __future__ import annotations

import json

import klayout.db as kdb
import pytest

from klayout_tools import abut_check
from klayout_tools.abut_check import MAX_CASES, ORIENTATIONS, run_abut_check
from klayout_tools.cli import main
from klayout_tools.decks import DrcRule
from klayout_tools.drc import DrcError, run_drc

_PR = (235, 4)
_MET1 = (68, 20)
_NWELL = (64, 20)

_TURNS = {None: kdb.Trans.R0, "y": kdb.Trans.M90, "x": kdb.Trans.M0}


def _write(path, cells, *, dbu=0.001, boundary=(0, 0, 2000, 2000)):
    """A stream with one cell per ``{name: [(layer, box), ...]}`` entry."""
    layout = kdb.Layout()
    layout.dbu = dbu
    for name, shapes in cells.items():
        cell = layout.create_cell(name)
        if boundary is not None:
            cell.shapes(layout.layer(*_PR)).insert(kdb.Box(*boundary))
        for layer, box in shapes:
            cell.shapes(layout.layer(*layer)).insert(kdb.Box(*box))
    layout.write(str(path))
    return str(path)


def _ab_streams(tmp_path):
    """``a``'s metal is flush with its right edge, ``b``'s is 100 nm in from
    its left edge: only ``a`` left of ``b`` leaves a sub-minimum met1 gap."""
    return [
        _write(tmp_path / "a.gds", {"a": [(_MET1, (1400, 800, 2000, 1200))]}),
        _write(tmp_path / "b.gds", {"b": [(_MET1, (100, 800, 600, 1200))]}),
    ]


def _violating_keys(report):
    return [
        (case["cell_a"], case["cell_b"], case["orientation"])
        for case in report["cases"]
        if case["violation_count"]
    ]


def _markers(violations):
    return sorted(
        (v["rule"], tuple(sorted(v["bbox"].items())), str(v["polygon"]))
        for v in violations
    )


def _placed_alone(tmp_path, files, case):
    """``case``'s placement, rebuilt from the report, in a stream of its own."""
    sources = [kdb.Layout() for _ in files]
    for source, path in zip(sources, files, strict=True):
        source.read(path)
    layout = kdb.Layout()
    layout.dbu = sources[0].dbu
    targets = {}
    for name in {case["cell_a"], case["cell_b"]}:
        cell = next(s.cell(name) for s in sources if s.cell(name))
        targets[name] = layout.create_cell(name)
        targets[name].copy_tree(cell)
    top = layout.create_cell("placement")
    placement = case["b_placement"]
    b_trans = kdb.Trans(kdb.Vector(placement["x"], placement["y"]))
    a, b = targets[case["cell_a"]], targets[case["cell_b"]]
    top.insert(kdb.CellInstArray(a.cell_index(), kdb.Trans()))
    top.insert(kdb.CellInstArray(b.cell_index(), b_trans * _TURNS[placement["mirror"]]))
    path = tmp_path / "alone.gds"
    layout.write(str(path))
    return str(path)


def _assert_matches_alone(tmp_path, files, report, deck="sky130"):
    for case in report["cases"]:
        alone = run_drc(_placed_alone(tmp_path, files, case), deck)
        key = (case["cell_a"], case["cell_b"], case["orientation"])
        assert _markers(case["violations"]) == _markers(alone["violations"]), key


def test_violation_is_keyed_to_the_one_order_and_orientation(tmp_path):
    report = run_abut_check(_ab_streams(tmp_path), "sky130")

    keys = [(c["cell_a"], c["cell_b"], c["orientation"]) for c in report["cases"]]
    assert keys == [(a, b, o) for a in "ab" for b in "ab" for o in ORIENTATIONS]
    assert _violating_keys(report) == [("a", "b", "side")]
    assert report["status"] == "violations"
    assert report["case_count"] == len(keys) == 20
    assert report["violating_case_count"] == 1
    assert report["violation_count"] == 1
    assert report["rule_counts"] == {"met1.space.1": 1}
    (violation,) = report["cases"][keys.index(("a", "b", "side"))]["violations"]
    # A's coordinate frame: the 100 nm gap just past A's right edge.
    assert violation["bbox"] == {
        "left": 2000,
        "bottom": 800,
        "right": 2100,
        "top": 1200,
    }
    assert "cell" not in violation


def test_rail_sharing_stack_violation_and_every_case_matches_alone(tmp_path):
    files = [
        # c reaches its top edge, d stops 100 nm short of its own: flipped on
        # top of each other they leave a sub-minimum gap across the shared rail.
        _write(tmp_path / "c.gds", {"c": [(_MET1, (800, 1400, 1200, 2000))]}),
        _write(tmp_path / "d.gds", {"d": [(_MET1, (800, 1400, 1200, 1900))]}),
    ]

    report = run_abut_check(files, "sky130")

    assert _violating_keys(report) == [
        ("c", "d", "stack-top"),
        ("d", "c", "stack-top"),
    ]
    _assert_matches_alone(tmp_path, files, report)


def test_cases_do_not_share_layer_presence(tmp_path, monkeypatch):
    """A ``requires_any_layer`` rule is gated on the whole stream. ``(e, e)``
    draws no nwell, so alone it is skipped; one stream that also held ``f``'s
    nwell would run it there and flag ``e``'s narrow metal."""
    deck = [
        DrcRule(
            id="met1.width.in_well",
            description="minimum met1 width over a well",
            layer=_MET1,
            check="width",
            threshold_dbu=200,
            requires_any_layer=(_NWELL,),
        )
    ]
    monkeypatch.setattr("klayout_tools.drc.get_deck", lambda name: deck)
    files = [
        _write(
            tmp_path / "cells.gds",
            {
                "e": [(_MET1, (800, 800, 900, 1400))],
                "f": [(_NWELL, (500, 500, 1500, 1500))],
            },
        )
    ]

    report = run_abut_check(files, "sky130", orientations="side")

    counts = {(c["cell_a"], c["cell_b"]): c["violation_count"] for c in report["cases"]}
    assert counts == {("e", "e"): 0, ("e", "f"): 1, ("f", "e"): 1, ("f", "f"): 0}
    assert report["coverage"]["rules_checked"] == ["met1.width.in_well"]
    _assert_matches_alone(tmp_path, files, report)


def test_whole_region_density_rule_sees_one_case_only(tmp_path, monkeypatch):
    """A density window spans its case's own extent: neighbouring cases in the
    same run cannot fill or dilute it."""
    deck = [
        DrcRule(
            id="met1.density.max",
            description="maximum met1 density",
            layer=_MET1,
            check="density",
            threshold_dbu=0,
            density_window_um=1.0,
            density_max=0.5,
        )
    ]
    monkeypatch.setattr("klayout_tools.drc.get_deck", lambda name: deck)
    files = [
        _write(
            tmp_path / "cells.gds",
            {
                "dense": [(_MET1, (0, 0, 2000, 2000))],
                "sparse": [(_MET1, (900, 900, 1100, 1100))],
            },
        )
    ]

    report = run_abut_check(files, "sky130", orientations="side,stack-top")

    assert ("sparse", "sparse", "side") not in _violating_keys(report)
    assert ("dense", "dense", "side") in _violating_keys(report)
    _assert_matches_alone(tmp_path, files, report)


@pytest.mark.parametrize("orientation", list(ORIENTATIONS))
def test_b_is_placed_against_the_named_side_of_a(tmp_path, orientation):
    # Boundaries of different sizes, neither anchored at its origin.
    files = [
        _write(tmp_path / "a.gds", {"a": []}, boundary=(100, 200, 1100, 2200)),
        _write(tmp_path / "b.gds", {"b": []}, boundary=(-300, -100, 400, 900)),
    ]

    report = run_abut_check(files, "sky130", orientations=orientation)

    case = report["cases"][1]
    assert (case["cell_a"], case["cell_b"]) == ("a", "b")
    boxes = {
        c["name"]: kdb.Box(*(c["box"][k] for k in ("left", "bottom", "right", "top")))
        for c in report["cells"]
    }
    placement = case["b_placement"]
    placed = boxes["b"].transformed(_TURNS[placement["mirror"]])
    placed = placed.moved(kdb.Vector(placement["x"], placement["y"]))
    a = boxes["a"]
    assert {
        "side": (placed.left, placed.bottom) == (a.right, a.bottom),
        "mirror-right": (placed.left, placed.bottom) == (a.right, a.bottom),
        "mirror-left": (placed.right, placed.bottom) == (a.left, a.bottom),
        "stack-top": (placed.left, placed.bottom) == (a.left, a.top),
        "stack-bottom": (placed.left, placed.top) == (a.left, a.bottom),
    }[orientation]
    expected_mirror = {"side": None, "mirror-right": "y", "mirror-left": "y"}
    assert placement["mirror"] == expected_mirror.get(orientation, "x")


def test_boundary_box_falls_back_to_the_cell_bbox(tmp_path):
    files = [
        _write(
            tmp_path / "a.gds",
            {"a": [(_MET1, (0, 0, 500, 400))]},
            boundary=None,
        )
    ]

    report = run_abut_check(files, "sky130", orientations="side")

    assert report["cells"][0]["box_source"] == "bbox"
    assert report["cases"][0]["b_placement"] == {"mirror": None, "x": 500, "y": 0}


def _many_cells(tmp_path, count):
    cells = {f"c{i:02d}": [(_MET1, (800, 800, 1400, 1200))] for i in range(count)}
    return [_write(tmp_path / "many.gds", cells)]


def test_a_request_at_the_case_limit_runs(tmp_path):
    report = run_abut_check(_many_cells(tmp_path, 20), "sky130", rules=["met1.space.1"])

    assert MAX_CASES == 2000
    assert report["case_count"] == len(report["cases"]) == report["case_limit"] == 2000
    assert report["violation_count"] == 0


def test_a_request_over_the_limit_is_refused_before_the_deck(tmp_path, monkeypatch):
    def forbidden(*args, **kwargs):
        raise AssertionError("deck work started for a refused request")

    monkeypatch.setattr(abut_check, "_prepare_drc", forbidden)
    monkeypatch.setattr(abut_check, "_evaluate_rule", forbidden)

    with pytest.raises(DrcError, match=r"2205 cases requested.*limit is 2000"):
        run_abut_check(_many_cells(tmp_path, 21), "sky130")


@pytest.mark.parametrize("count", [1, 4])
def test_one_deck_run_whatever_the_case_count(tmp_path, monkeypatch, count):
    calls = {"prepare": 0, "walk": []}
    prepare, evaluate = abut_check._prepare_drc, abut_check._evaluate_rule

    def counting_prepare(*args):
        calls["prepare"] += 1
        return prepare(*args)

    def recording_evaluate(rule, setup, state):
        calls["walk"].append(rule.id)
        evaluate(rule, setup, state)

    monkeypatch.setattr(abut_check, "_prepare_drc", counting_prepare)
    monkeypatch.setattr(abut_check, "_evaluate_rule", recording_evaluate)

    report = run_abut_check(
        _many_cells(tmp_path, count), "sky130", rules=["met1.space.1", "met1.width.1"]
    )

    assert calls["prepare"] == 1
    # The deck is walked once, in order: each rule covers every case in turn.
    cases = report["case_count"]
    first, second = sorted(set(calls["walk"]), key=calls["walk"].index)
    assert calls["walk"] == [first] * cases + [second] * cases


def test_a_marker_outside_its_case_fails_the_run(tmp_path, monkeypatch):
    evaluate = abut_check._evaluate_rule

    def misfiling(rule, setup, state):
        evaluate(rule, setup, state)
        for violation in state.violations:
            violation["cell"] = "elsewhere"

    monkeypatch.setattr(abut_check, "_evaluate_rule", misfiling)

    with pytest.raises(DrcError, match="reported a marker in cell 'elsewhere'"):
        run_abut_check(_ab_streams(tmp_path), "sky130")


def test_like_named_subcells_of_two_streams_stay_distinct(tmp_path):
    files = []
    for name, box in (("a", (1400, 800, 2000, 1200)), ("b", (100, 800, 600, 1200))):
        layout = kdb.Layout()
        layout.dbu = 0.001
        top, leaf = layout.create_cell(name), layout.create_cell("leaf")
        top.shapes(layout.layer(*_PR)).insert(kdb.Box(0, 0, 2000, 2000))
        leaf.shapes(layout.layer(*_MET1)).insert(kdb.Box(*box))
        top.insert(kdb.CellInstArray(leaf.cell_index(), kdb.Trans()))
        path = tmp_path / f"{name}.gds"
        layout.write(str(path))
        files.append(str(path))

    report = run_abut_check(files, "sky130")

    assert _violating_keys(report) == [("a", "b", "side")]


def test_cell_selects_named_cells_including_non_top_ones(tmp_path):
    layout = kdb.Layout()
    layout.dbu = 0.001
    top, child = layout.create_cell("top"), layout.create_cell("child")
    child.shapes(layout.layer(*_MET1)).insert(kdb.Box(0, 0, 500, 400))
    top.insert(kdb.CellInstArray(child.cell_index(), kdb.Trans()))
    path = str(tmp_path / "lib.gds")
    layout.write(path)

    report = run_abut_check([path], "sky130", cells=["child", "child"])

    assert [c["name"] for c in report["cells"]] == ["child"]
    assert report["case_count"] == len(ORIENTATIONS)


@pytest.mark.parametrize(
    ("streams", "kwargs", "message"),
    [
        ([{"a": []}, {"a": []}], {}, "is in both"),
        ([{"a": []}], {"cells": ["nope"]}, "not found in any input stream: 'nope'"),
        ([{"a": []}], {"orientations": "side,sideways"}, "unknown orientation"),
        ([{}], {}, "no cells to check"),
    ],
)
def test_bad_requests_are_refused(tmp_path, streams, kwargs, message):
    files = [
        _write(tmp_path / f"{index}.gds", cells) for index, cells in enumerate(streams)
    ]

    with pytest.raises(DrcError, match=message):
        run_abut_check(files, "sky130", **kwargs)


def test_mismatched_database_units_and_empty_cells_are_refused(tmp_path):
    fine = _write(tmp_path / "a.gds", {"a": []})
    coarse = _write(tmp_path / "b.gds", {"b": []}, dbu=0.005)
    empty = _write(tmp_path / "c.gds", {"c": []}, boundary=None)

    with pytest.raises(DrcError, match="different database units"):
        run_abut_check([fine, coarse], "sky130")
    with pytest.raises(DrcError, match="no area to abut against"):
        run_abut_check([empty], "sky130")


def _cli(capsys, *argv):
    code = main(["abut-check", *argv, "--format", "json"])
    captured = capsys.readouterr()
    # Errors (exit 1) use the envelope on stderr, reports go to stdout.
    return code, json.loads(captured.err if code == 1 else captured.out)


def test_cli_envelope_and_exit_codes(tmp_path, capsys):
    files = _ab_streams(tmp_path)

    code, report = _cli(capsys, *files, "--deck", "sky130")
    assert code == 3
    assert report["schema_version"] == 1
    assert report["engine"] == "curated"
    assert report["dbu_um"] == 0.001
    assert [f["content_hash"][:7] for f in report["files"]] == ["sha256:"] * 2
    assert report["provenance"]["deck"]["name"] == "sky130"
    assert report["provenance"]["input"] is None
    assert report["coverage"]["checked"]

    code, report = _cli(
        capsys, *files, "--deck", "sky130", "--orientations", "stack-top"
    )
    assert (code, report["status"], report["violation_count"]) == (0, "clean", 0)

    code, report = _cli(capsys, files[0], "--deck", "sky130", "--rules", "met1.width.1")
    assert (code, report["status"]) == (0, "clean_partial")
    assert report["rule_selection"]["selected"] == ["met1.width.1"]
    assert report["provenance"]["input"]["content_hash"].startswith("sha256:")

    code, report = _cli(capsys, files[0], "--deck", "sky130", "--rules", "met2.width.1")
    assert (code, report["status"]) == (4, "not_checked")


@pytest.mark.parametrize("engine", ["klayout", "both"])
def test_cli_refuses_other_engines(capsys, engine):
    code, report = _cli(capsys, "x.gds", "--deck", "sky130", "--engine", engine)

    assert code == 1
    assert "supports only --engine curated" in report["error"]["message"]


def test_cli_requires_a_deck(capsys):
    code, report = _cli(capsys, "x.gds")

    assert code == 1
    assert report["error"]["message"] == "abut-check requires --deck"


def test_cli_text_lists_only_violating_cases(tmp_path, capsys):
    code = main(["abut-check", *_ab_streams(tmp_path), "--deck", "sky130"])

    out = capsys.readouterr().out
    assert code == 3
    assert "1 of 20 cases violate" in out
    assert "met1.space.1" in out
    assert "stack-top" not in out
