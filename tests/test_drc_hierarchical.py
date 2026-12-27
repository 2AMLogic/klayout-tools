"""``klt drc --hierarchical`` / request field ``hierarchical`` (issue #11248):
the curated engine's opt-in hierarchical execution of ``poly.space.1``,
``li1.space.1`` and ``met1.space.1``, which #8312 kept out of the default
path because it changes spacing edge-pair counts."""

from __future__ import annotations

import json
import random
from dataclasses import replace

import klayout.db as kdb
import pytest

from klayout_tools.cli import _drc_batch_cmd, drc_cmd, main
from klayout_tools.cli.parser import create_parser
from klayout_tools.decks import DerivedLayer, get_deck
from klayout_tools.drc import DrcError, run_drc
from klayout_tools.drc_hierarchical import HIERARCHICAL_RULE_IDS, is_hierarchical_rule
from klayout_tools.drc_rerun_replay import _recorded_hierarchical

LI1, POLY, MET1 = (67, 20), (66, 20), (68, 20)
RULES = sorted(HIERARCHICAL_RULE_IDS)
SEEDS = range(24)
# All eight orientations, so rotated and mirrored instances both appear.
_TRANS = [kdb.Trans(angle, 0, 0) for angle in range(8)]


def _rand_box(rng, width, height):
    x, y = rng.randrange(0, width), rng.randrange(0, height)
    return kdb.Box(x, y, x + rng.randrange(50, 500), y + rng.randrange(50, 400))


def _reduced_case(path) -> str:
    """The #8312 reduced case as described: 0.001 um DBU, four shape
    definitions on 67/20, rotated, mirrored and arrayed instances -- each
    definition also draws a violating ``poly`` and ``met1`` pair."""
    layout = kdb.Layout()
    layout.dbu = 0.001
    li1, poly, met1 = (layout.layer(*layer) for layer in (LI1, POLY, MET1))
    bars = layout.create_cell("bars")  # li1 100 apart, poly 200, met1 130
    for layer, y, gap in ((li1, 0, 100), (poly, 1000, 200), (met1, 2000, 130)):
        bars.shapes(layer).insert(kdb.Box(0, y, 300, y + 200))
        bars.shapes(layer).insert(kdb.Box(300 + gap, y, 600 + gap, y + 200))
    wide = layout.create_cell("wide")  # 300 apart: clean
    wide.shapes(li1).insert(kdb.Box(0, 0, 300, 200))
    wide.shapes(li1).insert(kdb.Box(600, 0, 900, 200))
    comb = layout.create_cell("comb")  # teeth 160 apart: violating
    for i in range(3):
        comb.shapes(li1).insert(kdb.Box(i * 460, 0, i * 460 + 300, 200))
    stub = layout.create_cell("stub")
    stub.shapes(li1).insert(kdb.Box(0, 0, 300, 200))
    top = layout.create_cell("TOP")
    top.insert(kdb.CellInstArray(bars.cell_index(), kdb.Trans(2000, 2000)))
    top.insert(
        kdb.CellInstArray(comb.cell_index(), kdb.Trans(kdb.Trans.R90, 6000, 2000))
    )
    top.insert(
        kdb.CellInstArray(wide.cell_index(), kdb.Trans(kdb.Trans.M0, 2000, 6000))
    )
    top.insert(
        kdb.CellInstArray(stub.cell_index(), kdb.Trans(kdb.Trans.M90, 9000, 9000))
    )
    top.insert(
        kdb.CellInstArray(
            stub.cell_index(),
            kdb.Trans(12000, 0),
            kdb.Vector(300, 0),
            kdb.Vector(0, 200),
            3,
            2,
        )
    )
    top.insert(
        kdb.CellInstArray(
            bars.cell_index(),
            kdb.Trans(0, 12000),
            kdb.Vector(1000, 0),
            kdb.Vector(0, 1000),
            2,
            2,
        )
    )
    top.shapes(li1).insert(kdb.Box(1050, 2000, 1350, 2200))  # 150 from `bars`
    top.shapes(li1).insert(kdb.Box(30000, 30000, 30300, 30200))
    layout.write(str(path))
    return str(path)


def _leaf(layout, li1, rng, name, dense: bool):
    """One leaf definition: plain, abutting, notched, gapped or overlapping shapes."""
    cell = layout.create_cell(name)
    gaps = (-1, 0, 1) if dense else (130, 230)  # dbu added to the 170 dbu rule
    kind = rng.randrange(5)
    if kind == 0:
        for _ in range(rng.randrange(1, 2 + dense)):
            cell.shapes(li1).insert(_rand_box(rng, 400, 400))
    elif kind == 1:  # abutting tiles: seams that merge only when flat
        for box in ((0, 0, 300, 200), (300, 0, 600, 200), (0, 200, 600, 400)):
            cell.shapes(li1).insert(kdb.Box(*box))
    elif kind == 2:  # a notch at the threshold, or well clear of it
        gap = 170 + rng.choice(gaps)
        for box in (
            (0, 0, 2 * gap + 400, 100),
            (0, 0, 200, 500),
            (200 + gap, 0, 400 + gap, 500),
        ):
            cell.shapes(li1).insert(kdb.Box(*box))
    elif kind == 3:
        gap = 170 + rng.choice(gaps if not dense else (*gaps, -50, 50))
        cell.shapes(li1).insert(kdb.Box(0, 0, 300, 200))
        cell.shapes(li1).insert(kdb.Box(300 + gap, 0, 600 + gap, 200))
    else:
        cell.shapes(li1).insert(kdb.Box(0, 0, 400, 300))
        cell.shapes(li1).insert(kdb.Box(200, 150, 700, 500))
    return cell


def _place(rng, parent, cells, span: int, dense: bool) -> None:
    """Put a few of ``cells`` under ``parent`` as rotated, mirrored, arrayed or
    single instances, array pitches at the threshold when dense."""
    pitches = (300, 400, 600, 700, 470, 469, 471) if dense else (900, 1000, 1200)
    for _ in range(rng.randrange(1, 2 + 2 * dense)):
        cell = rng.choice(cells)
        trans = kdb.Trans(
            rng.choice(_TRANS), rng.randrange(-span, span), rng.randrange(-span, span)
        )
        if rng.random() < 0.5:
            parent.insert(
                kdb.CellInstArray(
                    cell.cell_index(),
                    trans,
                    kdb.Vector(rng.choice(pitches), 0),
                    kdb.Vector(0, rng.choice(pitches)),
                    rng.randrange(2, 4),
                    rng.randrange(1, 3),
                )
            )
        else:
            parent.insert(kdb.CellInstArray(cell.cell_index(), trans))


def _mixed_hierarchy(path, seed: int, dense: bool = True) -> str:
    """A seeded mixed-hierarchy layout on 67/20: leaf definitions from
    :func:`_leaf`; two levels of container cells; rotated, mirrored and
    arrayed instances from :func:`_place`; sometimes a second top cell.
    ``dense`` puts gaps and pitches at the threshold (failing layouts); the
    sparse variant spaces everything well beyond it (passing layouts)."""
    rng = random.Random(seed)
    layout = kdb.Layout()
    layout.dbu = 0.001
    li1 = layout.layer(*LI1)
    defs = [
        _leaf(layout, li1, rng, f"def{i}", dense) for i in range(rng.randrange(1, 5))
    ]
    spread = (600, 800, 1200) if dense else (2000, 2500, 3000)
    mid = layout.create_cell("mid")
    _place(rng, mid, defs, spread[0], dense)
    mid2 = layout.create_cell("mid2")
    for _ in range(rng.randrange(0, 1 + dense)):
        mid2.shapes(li1).insert(_rand_box(rng, 800, 800))
    _place(rng, mid2, [*defs, mid], spread[1], dense)
    top = layout.create_cell("top")
    for _ in range(rng.randrange(0, 1 + 2 * dense)):
        top.shapes(li1).insert(_rand_box(rng, 1500, 1500))
    _place(rng, top, [*defs, mid, mid2], spread[2], dense)
    if rng.random() < 0.3:
        _place(rng, layout.create_cell("top2"), [*defs, mid2], spread[1], dense)
    layout.write(str(path))
    return str(path)


def _boxes(report, rule=None) -> list[kdb.Box]:
    return [
        kdb.Box(*v["bbox"].values())
        for v in report["violations"]
        if rule is None or v["rule"] == rule
    ]


def _verdicts(report) -> set[tuple[str, str]]:
    """``(top cell, rule)`` pairs that reported anything."""
    return {(v["cell"], v["rule"]) for v in report["violations"]}


def _both(gds, **kwargs):
    flat = run_drc(gds, "sky130", rules=RULES, **kwargs)
    deep = run_drc(gds, "sky130", rules=RULES, hierarchical=True, **kwargs)
    return flat, deep


def _error(capsys) -> str:
    return json.loads(capsys.readouterr().err)["error"]["message"]


def test_registered_rules_are_the_ones_the_deep_path_accepts():
    deck = {rule.id: rule for rule in get_deck("sky130")}

    assert set(RULES) <= set(deck)
    assert {rule.id for rule in deck.values() if is_hierarchical_rule(rule)} == set(
        RULES
    )
    # The gate is the rule's shape, not just its id: a second layer, a
    # selection, a derived region or a text exemption sends it back to the
    # flat path, as does any other check kind.
    li1_space = deck["li1.space.1"]
    for field, value in (
        ("other_layer", LI1),
        ("other_derived_layer", DerivedLayer(LI1, sized_by_um=0.0, mode="overlapping")),
        ("layer_selection", "squares"),
        ("check", "width"),
        ("threshold_max_dbu", 1000),
        ("require_containment", True),
        ("band_spec", object()),
    ):
        assert not is_hierarchical_rule(replace(li1_space, **{field: value})), field


def test_default_report_carries_no_mode_block(tmp_path):
    gds = _reduced_case(tmp_path / "reduced.gds")

    report = run_drc(gds, "sky130", rules=RULES)
    explicit = run_drc(gds, "sky130", rules=RULES, hierarchical=False)

    assert "hierarchical" not in report
    assert report == explicit
    assert run_drc(gds, "sky130", rules=RULES, hierarchical=True)["hierarchical"] == {
        "rules": RULES
    }


def test_block_lists_only_selected_and_present_rules(tmp_path):
    gds = _reduced_case(tmp_path / "reduced.gds")
    layout = kdb.Layout()
    layout.dbu = 0.001
    layout.create_cell("TOP").shapes(layout.layer(*POLY)).insert(
        kdb.Box(0, 0, 300, 200)
    )
    poly_only = str(tmp_path / "poly.gds")
    layout.write(poly_only)

    selected = run_drc(gds, "sky130", rules=["li1.*"], hierarchical=True)
    ineligible = run_drc(gds, "sky130", rules=["li1.width.1"], hierarchical=True)
    absent = run_drc(poly_only, "sky130", rules=RULES, hierarchical=True)

    assert selected["hierarchical"] == {"rules": ["li1.space.1"]}
    assert ineligible["hierarchical"] == {"rules": []}
    assert (
        ineligible["violations"]
        == run_drc(gds, "sky130", rules=["li1.width.1"])["violations"]
    )
    assert absent["hierarchical"] == {"rules": ["poly.space.1"]}


def _assert_deep_matches_flat(flat, deep):
    assert _verdicts(flat) == _verdicts(deep)
    # Top-cell coordinates: every deep marker lands on a flat one, and the
    # deep path never reports fewer markers (#8312: it splits some).
    flat_boxes = _boxes(flat)
    assert deep["violation_count"] >= flat["violation_count"]
    for box in _boxes(deep):
        assert any(box.enlarged(2, 2).touches(other) for other in flat_boxes), box


def test_reduced_case_matches_flat_on_every_rule(tmp_path):
    gds = _reduced_case(tmp_path / "reduced.gds")

    flat, deep = _both(gds)

    _assert_deep_matches_flat(flat, deep)
    assert set(flat["rule_counts"]) == set(RULES)
    assert {v["cell"] for v in deep["violations"]} == {"TOP"}
    assert {v["source_cell"] for v in deep["violations"]} == {
        v["source_cell"] for v in flat["violations"]
    }


@pytest.mark.parametrize("dense", (True, False))
@pytest.mark.parametrize("seed", SEEDS)
def test_generated_mixed_hierarchy_matches_flat_verdict(tmp_path, seed, dense):
    gds = _mixed_hierarchy(tmp_path / f"mh{seed}.gds", seed, dense)

    flat, deep = _both(gds)

    _assert_deep_matches_flat(flat, deep)


def test_generated_layouts_cover_passing_and_failing(tmp_path):
    verdicts = {
        _both(_mixed_hierarchy(tmp_path / f"mh{seed}.gds", seed, dense))[1]["status"]
        for seed in SEEDS
        for dense in (True, False)
    }
    assert verdicts == {"violations", "clean_partial"}


def test_edge_pair_count_can_differ(tmp_path):
    # Seed 3 splits flat edge pairs across cell contexts: 9 flat, 11
    # hierarchical, same verdict -- the difference docs/cli/drc.md discloses.
    flat, deep = _both(_mixed_hierarchy(tmp_path / "mh3.gds", 3))

    assert deep["violation_count"] == 11 > flat["violation_count"] == 9
    assert deep["status"] == flat["status"] == "violations"


def _cli(gds, *flags) -> int:
    """The exit code of ``klt drc <gds> --deck sky130 --format json <flags>``."""
    return main(["drc", gds, "--deck", "sky130", "--format", "json", *flags])


def test_cli_flag_report_exit_code_and_text(tmp_path, capsys):
    gds = _reduced_case(tmp_path / "reduced.gds")
    out = tmp_path / "report.json"

    assert _cli(gds, "--hierarchical", "-o", str(out)) == 3
    report = json.loads(capsys.readouterr().out)
    assert report["hierarchical"] == {"rules": RULES}
    assert out.read_text() == json.dumps(report, indent=2) + "\n"
    main(
        [
            "drc",
            gds,
            "--deck",
            "sky130",
            "--rules",
            "li1.*",
            "--hierarchical",
            "--format",
            "text",
        ]
    )
    assert "hierarchical execution: li1.space.1" in capsys.readouterr().out


def test_cli_default_run_is_unchanged(tmp_path, capsys):
    gds = _reduced_case(tmp_path / "reduced.gds")

    assert _cli(gds, "--rules", "li1.space.1") == 3
    captured = capsys.readouterr()
    assert "hierarchical" not in json.loads(captured.out)
    assert captured.err == ""


def test_cli_rejects_flag_with_klayout_and_both_engines(tmp_path, capsys):
    gds = _reduced_case(tmp_path / "reduced.gds")
    for engine in ("klayout", "both"):
        assert _cli(gds, "--engine", engine, "--hierarchical") == 1
        assert "--hierarchical is not supported with --engine" in _error(capsys)


def test_cli_rejects_flag_with_check(tmp_path, capsys):
    gds = _reduced_case(tmp_path / "reduced.gds")
    report = tmp_path / "r.json"
    _cli(gds, "--rules", "li1.*", "--hierarchical")
    report.write_text(capsys.readouterr().out)

    code = main(["drc", "--check", str(report), "--hierarchical", "--format", "json"])

    assert code == 1
    assert "--hierarchical cannot be combined with --check" in _error(capsys)


def test_request_document_carries_the_flag(tmp_path, capsys):
    gds = _reduced_case(tmp_path / "reduced.gds")
    request = {
        "schema": "klt.drc.request/1",
        "file": gds,
        "deck": "sky130",
        "hierarchical": True,
    }

    assert main(["drc", json.dumps(request), "--format", "json"]) == 3
    assert json.loads(capsys.readouterr().out)["hierarchical"] == {"rules": RULES}
    request["hierarchical"] = "yes"
    assert main(["drc", json.dumps(request), "--format", "json"]) == 1
    assert "'hierarchical'" in _error(capsys)


def test_batch_request_keeps_the_flag():
    args = create_parser().parse_args(
        ["drc", "x.gds", "--deck", "sky130", "--hierarchical"]
    )

    request = _drc_batch_cmd.to_request(args, drc_cmd._REQUEST_FIELD_DESTS)

    assert request["hierarchical"] is True
    args.hierarchical = False
    assert "hierarchical" not in _drc_batch_cmd.to_request(
        args, drc_cmd._REQUEST_FIELD_DESTS
    )


def test_rerun_replays_the_recorded_mode(tmp_path, capsys):
    gds = _mixed_hierarchy(tmp_path / "mh3.gds", 3)
    report = tmp_path / "r.json"
    _cli(gds, "--rules", "li1.space.1", "--hierarchical")
    report.write_text(capsys.readouterr().out)
    assert json.loads(report.read_text())["violation_count"] == 11

    code = main(["drc", gds, "--check", str(report), "--rerun", "--format", "json"])

    assert code == 0
    assert json.loads(capsys.readouterr().out)["status"] == "match"


def test_recorded_mode_block_is_validated():
    assert _recorded_hierarchical({}) is False
    assert _recorded_hierarchical({"hierarchical": {"rules": []}}) is True
    for malformed in (True, {"rules": "li1.space.1"}, {"rules": [1]}, {}):
        with pytest.raises(DrcError, match="'hierarchical' must be an object"):
            _recorded_hierarchical({"hierarchical": malformed})


def test_negative_control_runs_in_the_same_mode(tmp_path, capsys, monkeypatch):
    from klayout_tools import drc_negative_control

    control = _reduced_case(tmp_path / "control.gds")
    gds = _mixed_hierarchy(tmp_path / "mh0.gds", 0)
    seen = []
    real = drc_negative_control.run_drc

    def spy(path, deck_name, **kwargs):
        seen.append(kwargs.get("hierarchical", False))
        return real(path, deck_name, **kwargs)

    monkeypatch.setattr(drc_negative_control, "run_drc", spy)
    run_drc(gds, "sky130", rules=RULES, negative_control=control, hierarchical=True)
    run_drc(gds, "sky130", rules=RULES, negative_control=control)
    assert seen == [True, False]  # one control run per call, in the caller's mode

    monkeypatch.setattr(drc_negative_control, "run_drc", real)
    report = tmp_path / "r.json"
    main(
        [
            "drc",
            gds,
            "--deck",
            "sky130",
            "--rules",
            "li1.*",
            "--hierarchical",
            "--negative-control",
            control,
            "--format",
            "json",
        ]
    )
    report.write_text(capsys.readouterr().out)
    committed = json.loads(report.read_text())
    assert committed["negative_control"]["status"] == "passed"
    assert committed["hierarchical"] == {"rules": ["li1.space.1"]}
    assert (
        main(["drc", gds, "--check", str(report), "--rerun", "--format", "json"]) == 0
    )


def test_tile_context_runs_hierarchically(tmp_path):
    gds = _mixed_hierarchy(tmp_path / "mh3.gds", 3)

    flat, deep = _both(gds, tile="3x1")

    _assert_deep_matches_flat(flat, deep)
    assert deep["tile"] == {"columns": 3, "rows": 1}
    assert deep["hierarchical"] == {"rules": ["li1.space.1"]}
