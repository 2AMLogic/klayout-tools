"""The gate role's opt-in perimeter antenna rule (spec ``gate_antenna``, issue
#11774) and the ``antenna_rules_not_evaluated`` disclosure without it.

Every expected ratio is computed by hand from the fixture's geometry:

    ratio = poly outline outside diffusion x thickness / (poly AND diffusion)

with sky130's ``.poly.1`` values, thickness 0.18 um and limit 50. The report
modes are covered in ``test_erc_antenna_gate_modes.py``.
"""

from __future__ import annotations

import json
import math

import klayout.db as kdb
import pytest

from klayout_tools.cli import main
from klayout_tools.erc import ErcError, run_erc, validate_erc_spec

POLY, DIFF, LICON = (66, 20), (65, 20), (66, 44)
LI1, LI1_LABEL, RES_MARK = (67, 20), (67, 5), (66, 13)

#: A 0.15 um poly finger crossing a 0.42 um diffusion: 0.063 um^2 of gate.
GATE_UM2 = 0.063
#: 20 um tail: outline 2 x (0.15 + 20) = 40.3, less the 2 x 0.42 over diffusion.
LONG_PERIMETER = 39.46
LONG_RATIO = LONG_PERIMETER * 0.18 / GATE_UM2  # 112.742857
#: 0.75 um stub: outline 1.8 - 0.84 = 0.96.
STUB_RATIO = 0.96 * 0.18 / GATE_UM2  # 2.742857


@pytest.fixture
def tmp_path(tmp_path):
    """A repo root, so ``--check`` can resolve the report's ``file``."""
    (tmp_path / ".git").mkdir()
    return tmp_path


class _Draw:
    def __init__(self, dbu=0.001) -> None:
        self.layout = kdb.Layout()
        self.layout.dbu = dbu
        self.top = self.layout.create_cell("TOP")

    def box(self, layer, x0, y0, x1, y1) -> None:
        self.top.shapes(self.layout.layer(*layer)).insert(kdb.DBox(x0, y0, x1, y1))

    def polygon(self, layer, points) -> None:
        polygon = kdb.DPolygon([kdb.DPoint(x, y) for x, y in points])
        self.top.shapes(self.layout.layer(*layer)).insert(polygon)

    def label(self, text, x, y) -> None:
        self.top.shapes(self.layout.layer(*LI1_LABEL)).insert(kdb.DText(text, x, y))

    def finger(self, x, tail, *, contact=True) -> None:
        """One 0.15 um gate at ``x`` whose poly runs ``tail`` um up from y=0,
        contacted to a small li1 pad at its top end."""
        self.box(POLY, x, 0, x + 0.15, tail)
        self.box(DIFF, x - 0.3, 0.1, x + 0.45, 0.52)
        if contact:
            self.box(LICON, x + 0.02, tail - 0.12, x + 0.12, tail - 0.06)
            self.box(LI1, x, tail - 0.19, x + 0.15, tail)

    def write(self, path) -> str:
        self.layout.write(str(path))
        return str(path)


def _spec(tmp_path, *, gate_antenna=None, active=True, **extra) -> str:
    gate = {"name": "poly", "layer": "66/20", "role": "gate"}
    if active:
        gate["active_layer"] = "65/20"
    body = {
        "stackup": [
            gate,
            {"name": "li1", "layer": "67/20", "label_layer": "67/5"},
        ],
        "vias": [{"name": "licon1", "layer": "66/44", "between": ["poly", "li1"]}],
        **({"gate_antenna": gate_antenna} if gate_antenna is not None else {}),
        **extra,
    }
    path = tmp_path / "gate.erc.json"
    path.write_text(json.dumps(body))
    return str(path)


def _run(tmp_path, draw, *, pdk="sky130", options=None, **spec):
    gds = draw.write(tmp_path / "gate.gds")
    return run_erc(gds, _spec(tmp_path, **spec), pdk=pdk, **(options or {}))


def _long(x=0.0) -> _Draw:
    draw = _Draw()
    draw.finger(x, 20.0)
    return draw


def _cov_ids(report, key):
    return {(r["id"], r["reason"]) for r in report["coverage"][key]}


# --- without the opt-in: unchanged, but disclosed ----------------------------


def test_without_opt_in_the_long_poly_passes_and_the_rule_is_named(tmp_path):
    report = _run(tmp_path, _long())
    gate = report["gates"][0]
    assert report["status"] == "clean"
    assert gate["antenna_verdict"] == "pass"
    poly, li1 = gate["levels"]
    assert "gate_antenna" not in poly
    assert poly["verdict"] == "unchecked" and poly["antenna_ratio_max"] is None
    # Cumulative area: poly 3.0 um^2 + li1 pad 0.0285 um^2, over 0.063.
    assert li1["antenna_ratio"] == pytest.approx((3.0 + 0.0285) / GATE_UM2, rel=1e-5)
    assert _cov_ids(report, "inapplicable") == {
        ('antenna:["gate_reference_levels"]', "gate_reference_level")
    }
    [entry] = report["antenna_rules_not_evaluated"]
    assert entry["rule"] == ".poly.1"
    assert (entry["pdk"], entry["layer"]) == ("sky130", "poly")
    assert entry["reason"] == "not_requested"
    assert entry["source"].endswith("table-Ia-antenna-rules-s8d.csv")


@pytest.mark.parametrize(
    ("pdk", "rule"), [("gf180mcu", "ANT.1"), ("ihp-sg13g2", "Ant.a")]
)
@pytest.mark.parametrize("gate_antenna", [None, {}])
def test_other_pdks_name_their_own_unevaluated_rule(tmp_path, pdk, rule, gate_antenna):
    report = _run(tmp_path, _long(), pdk=pdk, gate_antenna=gate_antenna)
    [entry] = report["antenna_rules_not_evaluated"]
    assert (entry["rule"], entry["reason"]) == (rule, "not_built_in")


def test_no_pdk_reports_no_unevaluated_rule(tmp_path):
    assert "antenna_rules_not_evaluated" not in _run(tmp_path, _long(), pdk=None)


# --- with the opt-in ---------------------------------------------------------


def test_poly_only_antenna_is_a_gate_level_violation(tmp_path):
    before = _run(tmp_path, _long())
    report = _run(tmp_path, _long(), gate_antenna={})
    gate = report["gates"][0]
    poly, li1 = gate["levels"]
    assert poly["antenna_ratio"] == pytest.approx(LONG_RATIO, rel=1e-5)
    assert poly["antenna_ratio_max"] == 50.0
    assert poly["verdict"] == "violate"
    assert "rule '.poly.1', 'Max EA/A w/o diode'" in poly["antenna_ratio_source"]
    detail = poly["gate_antenna"]
    assert detail["quantity"] == "perimeter_area"
    assert detail["unavailable_reason"] is None
    assert detail["perimeter_um"] == pytest.approx(LONG_PERIMETER)
    assert detail["thickness_um"] == 0.18
    assert "rule '.poly.1', 'FLT' column" in detail["thickness_source"]
    assert detail["sidewall_area_um2"] == pytest.approx(LONG_PERIMETER * 0.18)
    assert detail["gate_area_um2"] == pytest.approx(GATE_UM2)
    assert detail["polygon_count"] == 1
    assert gate["antenna_verdict"] == "violate"
    assert report["status"] == "violations"
    assert report["erc_status"] == "clean"
    assert 'antenna:["gate0","poly"]' in report["coverage"]["checked"]
    assert report["coverage"]["inapplicable"] == []
    assert "antenna_rules_not_evaluated" not in report
    # The metal level is graded exactly as without the opt-in.
    assert li1 == before["gates"][0]["levels"][1]


def test_short_stub_passes_the_gate_level(tmp_path):
    draw = _Draw()
    draw.finger(0.0, 0.75)
    report = _run(tmp_path, draw, gate_antenna={})
    poly = report["gates"][0]["levels"][0]
    assert poly["antenna_ratio"] == pytest.approx(STUB_RATIO, rel=1e-5)
    assert poly["verdict"] == "pass" and poly["remedy"] is None
    assert report["gates"][0]["antenna_verdict"] == "pass"
    assert report["status"] == "clean"
    assert len(report["coverage"]["checked"]) == 2


@pytest.mark.parametrize("dbu", [0.001, 0.0001])
def test_chamfered_poly_exceeds_sky130_limit_at_both_resolutions(tmp_path, capsys, dbu):
    draw = _Draw(dbu)
    draw.polygon(POLY, [(0, 0), (0.15, 0), (0.15, 8.96), (0.065, 9.045), (0, 9.045)])
    draw.box(DIFF, -0.3, 0.1, 0.45, 0.52)
    draw.box(LICON, 0.02, 0.6, 0.12, 0.7)
    draw.box(LI1, 0, 0.56, 0.15, 0.75)
    gds = draw.write(tmp_path / "gate.gds")
    spec = _spec(tmp_path, gate_antenna={})
    assert main(["erc", gds, spec, "--pdk", "sky130", "--format", "json"]) == 3
    report = json.loads(capsys.readouterr().out)
    [gate] = report["gates"]
    poly, li1 = gate["levels"]
    # Cut the corner off a rectangle and exclude both sides over diffusion.
    perimeter = 2 * (0.15 + 9.045) - 2 * 0.085 + math.sqrt(2) * 0.085 - 2 * 0.42
    assert poly["gate_antenna"]["perimeter_um"] == pytest.approx(perimeter, abs=5e-10)
    assert poly["antenna_ratio"] == pytest.approx(perimeter * 0.18 / GATE_UM2, abs=5e-7)
    assert (poly["verdict"], li1["verdict"]) == ("violate", "pass")
    assert gate["antenna_verdict"] == "violate" and report["status"] == "violations"


@pytest.mark.parametrize("dbu", [0.001, 0.0001])
@pytest.mark.parametrize("with_stub", [True, False])
def test_half_square_nm_gate_overlap(tmp_path, dbu, with_stub):
    draw = _Draw(dbu)
    draw.box(POLY, 2, 0, 2.15, 0.75)
    draw.polygon(DIFF, [(1, 0), (2.001, 0), (1, 1.001)])
    draw.box(LICON, 2.02, 0.6, 2.12, 0.7)
    draw.box(LI1, 2, 0.56, 2.15, 0.75)
    if with_stub:
        draw.finger(0, 0.75)
        draw.box(LI1, 0, 0.56, 2.15, 0.75)
    report = _run(tmp_path, draw, gate_antenna={})
    [gate] = report["gates"]
    poly = gate["levels"][0]
    # The triangle covers 1 nm on each of two sides of the poly at x=2.
    oxide = 0.001**2 / 2
    perimeter = 2 * (0.15 + 0.75) - 2 * 0.001
    detail = poly["gate_antenna"]
    assert detail["polygon_count"] == (2 if with_stub else 1)
    assert detail["gate_area_um2"] == oxide
    assert gate["gate_area_um2"] == pytest.approx(
        oxide + (GATE_UM2 if with_stub else 0)
    )
    assert poly["antenna_ratio"] == pytest.approx(perimeter * 0.18 / oxide, abs=5e-7)
    assert poly["verdict"] == "violate" and report["status"] == "violations"


@pytest.mark.parametrize(
    ("limit", "verdict"), [(112.742857, "violate"), (LONG_RATIO, "pass")]
)
def test_unrounded_ratio_determines_gate_verdict(tmp_path, limit, verdict):
    report = _run(
        tmp_path, _long(), gate_antenna={"max_ratio": limit, "source": "test"}
    )
    poly, li1 = report["gates"][0]["levels"]
    # Both display identically. Only the smaller limit is exceeded.
    assert poly["antenna_ratio"] == 112.742857
    assert (poly["verdict"], li1["verdict"]) == (verdict, "pass")
    assert report["status"] == ("violations" if verdict == "violate" else "clean")


@pytest.mark.parametrize("dbu", [0.001, 0.0001])
def test_rectangular_gate_exactly_at_sky130_limit_passes(tmp_path, dbu):
    draw = _Draw(dbu)
    draw.box(POLY, 0, 0, 0.1, 4.858)
    draw.box(DIFF, -0.2, 0.1, 0.3, 0.433)
    draw.box(LICON, 0.02, 0.6, 0.08, 0.7)
    draw.box(LI1, 0, 0.56, 0.1, 0.75)
    report = _run(tmp_path, draw, gate_antenna={})
    poly = report["gates"][0]["levels"][0]
    # 9.25 µm of field perimeter × 0.180 µm / 0.0333 µm² = 50 exactly.
    assert poly["antenna_ratio"] == poly["antenna_ratio_max"] == 50
    assert poly["verdict"] == "pass" and report["status"] == "clean"


def test_poly_only_gate_with_no_contact_at_all(tmp_path):
    draw = _Draw()
    draw.finger(0.0, 20.0, contact=False)
    report = _run(tmp_path, draw, gate_antenna={})
    assert report["gates"][0]["antenna_verdict"] == "violate"


def test_gates_in_a_placed_child_cell_are_measured_in_place(tmp_path):
    draw = _long()
    parent = draw.layout.create_cell("PARENT")
    for x_um in (0, 10):
        trans = kdb.Trans(x_um * 1000, 0)
        parent.insert(kdb.CellInstArray(draw.top.cell_index(), trans))
    report = _run(tmp_path, draw, gate_antenna={})
    assert len(report["gates"]) == 2
    for gate in report["gates"]:
        ratio = gate["levels"][0]["antenna_ratio"]
        assert ratio == pytest.approx(LONG_RATIO, rel=1e-5)


def test_multi_finger_gate_counts_every_finger_and_its_field_outline(tmp_path):
    draw = _Draw()
    draw.box(POLY, 0, -0.2, 1.15, 0)  # the strap joining three fingers
    for x in (0, 0.5, 1.0):
        draw.box(POLY, x, 0, x + 0.15, 1.5)
    draw.box(DIFF, -0.3, 0.2, 1.45, 1.2)
    report = _run(tmp_path, draw, gate_antenna={})
    detail = report["gates"][0]["levels"][0]["gate_antenna"]
    # Comb outline 11.7 um, less six 1.0 um edges over diffusion.
    assert detail["perimeter_um"] == pytest.approx(5.7)
    assert detail["gate_area_um2"] == pytest.approx(3 * 0.15 * 1.0)
    assert report["gates"][0]["levels"][0]["antenna_ratio"] == pytest.approx(2.28)


def test_poly_resistor_body_is_measured_as_drawn(tmp_path):
    """A ``devices[]`` body cuts the net apart for connectivity, but the poly
    was etched in one piece: the numerator keeps the whole outline."""
    draw = _long()
    draw.box(RES_MARK, -0.1, 2.0, 0.25, 18.0)
    report = _run(
        tmp_path,
        draw,
        gate_antenna={},
        devices=[{"name": "rpoly", "body_layer": "66/13", "on": "poly"}],
    )
    [gate] = report["gates"]
    poly = gate["levels"][0]
    assert poly["step_area_um2"] == pytest.approx(0.15 * 2.0)  # carved net
    assert poly["gate_antenna"]["perimeter_um"] == pytest.approx(LONG_PERIMETER)
    assert poly["antenna_ratio"] == pytest.approx(LONG_RATIO, rel=1e-5)


def test_each_drawn_polygon_is_its_own_antenna(tmp_path):
    """Two gate polygons and a gateless one on one net through li1: the long
    finger is not diluted by the large gate, and the gateless poly is not
    counted. Summed over the net the ratio would be 2.2, a false pass."""
    draw = _Draw()
    draw.finger(0.0, 20.0, contact=False)
    draw.box(POLY, 5, 0, 7, 2)
    draw.box(DIFF, 4.8, 0.1, 7.2, 1.9)
    draw.box(POLY, 9, 0, 9.15, 30)  # no diffusion: a poly jumper
    draw.box(LICON, 0.02, 0.6, 0.12, 0.7)
    draw.box(LICON, 5.1, 1.92, 5.2, 1.98)
    draw.box(LICON, 9.02, 0.6, 9.12, 0.7)
    draw.box(LI1, 0, 0.6, 9.15, 0.7)
    draw.box(LI1, 5.1, 0.6, 5.2, 1.98)
    report = _run(tmp_path, draw, gate_antenna={})
    [gate] = report["gates"]
    detail = gate["levels"][0]["gate_antenna"]
    assert detail["polygon_count"] == 2
    assert detail["gate_area_um2"] == pytest.approx(GATE_UM2)  # the worst one
    assert gate["gate_area_um2"] == pytest.approx(GATE_UM2 + 3.6)
    assert gate["levels"][0]["antenna_ratio"] == pytest.approx(LONG_RATIO, rel=1e-5)


def test_another_nets_polygon_inside_the_bbox_is_not_borrowed(tmp_path):
    draw = _Draw()
    for x in (0.0, 10.0):
        draw.finger(x, 0.75)
    draw.box(LI1, 0, 0.56, 10.15, 0.75)
    draw.label("A", 1, 0.65)
    draw.finger(5.0, 0.4, contact=False)
    draw.box(POLY, 5, -20, 5.15, 0)
    report = _run(tmp_path, draw, gate_antenna={})
    by_net = {g["net"]: g["levels"][0] for g in report["gates"]}
    assert by_net["A"]["verdict"] == "pass"
    assert by_net["A"]["gate_antenna"]["polygon_count"] == 2
    assert by_net[None]["verdict"] == "violate"


def test_gate_violation_gets_no_diode_or_metal_jump_remedy(tmp_path):
    draw = _long()
    draw.box(LI1, 0, 19.81, 30, 20.0)  # li1 violates its own limit too
    report = _run(tmp_path, draw, gate_antenna={})
    poly, li1 = report["gates"][0]["levels"]
    assert poly["remedy"]["type"] == "perimeter_reduction"
    assert poly["remedy"]["target_layer"] is None
    assert li1["verdict"] == "violate"
    assert li1["remedy"]["type"] == "diode_insertion"


def test_metal_violation_never_jumps_to_a_passing_gate_level(tmp_path):
    draw = _Draw()
    draw.finger(0.0, 0.75)
    draw.box(LI1, 0, 0.56, 30, 0.75)
    report = _run(tmp_path, draw, gate_antenna={})
    poly, li1 = report["gates"][0]["levels"]
    assert (poly["verdict"], li1["verdict"]) == ("pass", "violate")
    assert li1["remedy"]["type"] == "diode_insertion"


# --- where the values come from ----------------------------------------------


def test_spec_values_override_and_are_cited(tmp_path):
    report = _run(
        tmp_path,
        _long(),
        gate_antenna={"max_ratio": 200, "thickness_um": 0.2, "source": "fab note 7"},
    )
    poly = report["gates"][0]["levels"][0]
    assert poly["antenna_ratio"] == pytest.approx(
        LONG_PERIMETER * 0.2 / GATE_UM2, rel=1e-5
    )
    assert poly["antenna_ratio_max"] == 200.0 and poly["verdict"] == "pass"
    assert poly["antenna_ratio_source"] == "spec gate_antenna: fab note 7"
    assert poly["gate_antenna"]["thickness_source"] == "spec gate_antenna: fab note 7"


def test_spec_thickness_alone_keeps_the_built_in_limit(tmp_path):
    report = _run(tmp_path, _long(), gate_antenna={"thickness_um": 0.07, "source": "x"})
    poly = report["gates"][0]["levels"][0]
    assert poly["antenna_ratio"] == pytest.approx(
        LONG_PERIMETER * 0.07 / GATE_UM2, rel=1e-5
    )
    assert poly["antenna_ratio_max"] == 50.0 and poly["verdict"] == "pass"
    assert "Max EA/A w/o diode" in poly["antenna_ratio_source"]


def test_spec_values_grade_without_a_pdk(tmp_path):
    report = _run(
        tmp_path,
        _long(),
        pdk=None,
        gate_antenna={"max_ratio": 50, "thickness_um": 0.18, "source": "x"},
    )
    assert report["gates"][0]["antenna_verdict"] == "violate"
    assert report["status"] == "violations"


@pytest.mark.parametrize(
    ("pdk", "values", "reason"),
    [
        (None, {}, "missing_antenna_pdk"),
        (None, {"thickness_um": 0.18, "source": "x"}, "missing_antenna_pdk"),
        (None, {"max_ratio": 50, "source": "x"}, "missing_film_thickness"),
        ("gf180mcu", {}, "missing_antenna_limit"),
    ],
)
def test_a_requested_rule_with_a_missing_value_is_skipped(
    tmp_path, pdk, values, reason
):
    report = _run(tmp_path, _long(), pdk=pdk, gate_antenna=values)
    poly = report["gates"][0]["levels"][0]
    assert poly["verdict"] == "unchecked"
    assert poly["gate_antenna"]["unavailable_reason"] == reason
    assert poly["gate_antenna"]["perimeter_um"] is None
    assert ('antenna:["gate0","poly"]', reason) in _cov_ids(report, "skipped")


def test_without_active_layer_the_gate_level_is_disclosed(tmp_path):
    draw = _Draw()
    draw.finger(0.0, 0.75)
    report = _run(tmp_path, draw, active=False, gate_antenna={})
    gate = report["gates"][0]
    assert gate["levels"][0]["verdict"] == "unchecked"
    assert gate["levels"][0]["antenna_ratio_max"] is None
    assert gate["antenna_verdict"] == "pass_partial"
    assert report["status"] == "clean_partial"
    assert ('antenna:["gate_levels"]', "missing_active_layer") in _cov_ids(
        report, "skipped"
    )
    assert report["coverage"]["inapplicable"] == []
    [entry] = report["antenna_rules_not_evaluated"]
    assert (entry["rule"], entry["reason"]) == (".poly.1", "missing_active_layer")


def test_nothing_graded_lists_every_skipped_level(tmp_path):
    report = _run(tmp_path, _long(), pdk=None, gate_antenna={})
    assert report["status"] == "not_checked"
    assert _cov_ids(report, "skipped") == {
        ('antenna:["gate0","poly"]', "missing_antenna_pdk"),
        ('antenna:["gate0","li1"]', "missing_antenna_pdk"),
    }


# --- spec validation ---------------------------------------------------------


@pytest.mark.parametrize(
    ("value", "match"),
    [
        (True, "gate_antenna must be a JSON object"),
        ({"thickness": 1}, "thickness"),
        ({"max_ratio": 0, "source": "x"}, "max_ratio must be a finite number > 0"),
        ({"thickness_um": "0.18", "source": "x"}, "thickness_um must be a finite"),
        ({"max_ratio": 50}, "citing where max_ratio comes from"),
        ({"max_ratio": 50, "thickness_um": 1, "source": " "}, "max_ratio comes"),
        ({"source": "x"}, "cites nothing"),
    ],
)
def test_gate_antenna_rejections(tmp_path, value, match):
    with pytest.raises(ErcError, match=match):
        validate_erc_spec(_spec(tmp_path, gate_antenna=value))


def test_antenna_limits_on_the_gate_layer_points_at_gate_antenna(tmp_path):
    limit = {"layer": "poly", "max_ratio": 50, "source": "x"}
    with pytest.raises(ErcError, match="gate role.*'gate_antenna'"):
        validate_erc_spec(_spec(tmp_path, antenna_limits=[limit]))
