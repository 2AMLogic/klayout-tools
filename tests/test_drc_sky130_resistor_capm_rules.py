"""sky130 ``capm.8`` and poly-resistor ``rpm.3`` / ``rpm.7`` deck rules (issue #10367).

The three rules sat under NOT ENFORCED with no open issue asking for them.
``capm.8`` and ``rpm.7`` are plain two-layer separations; ``rpm.3`` is
transcribed with the resistor operand derived on the checked side. The other
three ids of the same report -- ``poly.9``, ``licon.1b/c`` and ``hvnwell.8``
-- stay disclosed, and the tests at the end pin why.
"""

from __future__ import annotations

import klayout.db as kdb
import pytest

from helpers.pdk_install_fixtures import make_install
from helpers.pdk_install_fixtures import pdk_isolation as pdk_isolation
from klayout_tools.decks import get_deck, get_unmodeled_rules
from klayout_tools.drc import run_drc
from klayout_tools.gen import generate

pytestmark = pytest.mark.usefixtures("pdk_isolation")

CAPM, VIA = (89, 44), (68, 44)
RPM, URPM = (86, 20), (79, 20)
POLY, POLY_RS, PSDM = (66, 20), (66, 13), (94, 20)

CAPM_VIA_RULE = "capm.separation.via.1"
RPM_POLY_RULE = "rpm.separation.poly.1"
RPM_ENCLOSURE_RULE = "poly_rs.enclosed.rpm.1"


def _write(tmp_path, name, boxes):
    """Write ``boxes`` into one 1 nm-dbu top cell and return its path."""
    layout = kdb.Layout()
    layout.dbu = 0.001
    top = layout.create_cell("TOP")
    for (layer, datatype), box in boxes:
        top.shapes(layout.layer(layer, datatype)).insert(box)
    path = tmp_path / f"{name}.gds"
    layout.write(str(path))
    return str(path)


def _count(path, rule):
    report = run_drc(path, "sky130")
    assert rule in report["coverage"]["checked"], report["coverage"]
    return report["rule_counts"].get(rule, 0)


# capm.8: capm.separation(via, 0.14, euclidian) -- the met1/met2 via, not the
# via3 that lands the met3 MiM plate (that is capm.5, capm.separation.via3.1).
def _capm_via(gap_dbu, via=None):
    """A 3um capm plate at the origin and a 0.2um via ``gap_dbu`` right of it."""
    return [
        (CAPM, kdb.Box(0, 0, 3000, 3000)),
        (VIA, via or kdb.Box(3000 + gap_dbu, 1400, 3200 + gap_dbu, 1600)),
    ]


@pytest.mark.parametrize(("gap_dbu", "expected"), [(135, 1), (140, 0)])
def test_capm_must_keep_014um_from_via(tmp_path, gap_dbu, expected):
    assert (
        _count(_write(tmp_path, f"capm_{gap_dbu}", _capm_via(gap_dbu)), CAPM_VIA_RULE)
        == expected
    )


def test_via_under_a_capm_plate_is_not_a_separation_finding(tmp_path):
    """A separation check measures facing edges, so a via the plate covers is
    not reported -- by this deck or by the source rule, although the DRM
    words capm.8 as "no overlap"."""
    boxes = _capm_via(0, via=kdb.Box(1400, 1400, 1600, 1600))

    assert _count(_write(tmp_path, "capm_covered", boxes), CAPM_VIA_RULE) == 0


def test_via_abutting_capm_is_reported_though_the_source_drops_it(tmp_path):
    """The one strict difference from capm.8: the source's
    ``polygons.without_area(0)`` drops the zero-area pair of a via touching
    the plate; this deck reports it."""
    assert _count(_write(tmp_path, "capm_touch", _capm_via(0)), CAPM_VIA_RULE) == 1


def test_capm_via_rule_cites_capm_8():
    (rule,) = [r for r in get_deck("sky130") if r.id == CAPM_VIA_RULE]

    assert rule.check == "separation" and rule.threshold_dbu == 140
    assert rule.layer == CAPM and rule.other_layer == VIA
    assert rule.derived_layer is None
    assert rule.scope == "capm"
    assert rule.provenance.rule_id == "capm.8"
    assert rule.provenance.source_path == "sky130/klayout/sky130.lydrc"


# rpm.7: rpm.separation(poly, 0.2, euclidian).
def _rpm_poly(poly_box):
    """A 3um rpm box at the origin and the given poly."""
    return [(RPM, kdb.Box(0, 0, 3000, 3000)), (POLY, poly_box)]


@pytest.mark.parametrize(("gap_dbu", "expected"), [(195, 1), (200, 0)])
def test_rpm_must_keep_020um_from_poly(tmp_path, gap_dbu, expected):
    boxes = _rpm_poly(kdb.Box(3000 + gap_dbu, 1000, 3200 + gap_dbu, 2000))

    assert _count(_write(tmp_path, f"rpm_{gap_dbu}", boxes), RPM_POLY_RULE) == expected


def test_poly_touching_rpm_is_reported(tmp_path):
    assert (
        _count(
            _write(tmp_path, "rpm_touch", _rpm_poly(kdb.Box(3000, 1000, 3200, 2000))),
            RPM_POLY_RULE,
        )
        == 1
    )


def test_resistor_poly_inside_rpm_is_not_a_separation_finding(tmp_path):
    """The resistor body is drawn under rpm (rpm.3 asks 0.2um of it). A
    separation check pairs only facing edges, so poly a plate covers, flush
    with its edge included, is clean here and in the source rule."""
    inside = _count(
        _write(tmp_path, "rpm_inside", _rpm_poly(kdb.Box(500, 500, 2500, 2500))),
        RPM_POLY_RULE,
    )
    flush = _count(
        _write(tmp_path, "rpm_flush", _rpm_poly(kdb.Box(500, 500, 3000, 2500))),
        RPM_POLY_RULE,
    )

    assert inside == 0
    assert flush == 0


def test_rpm_poly_rule_cites_rpm_7():
    (rule,) = [r for r in get_deck("sky130") if r.id == RPM_POLY_RULE]

    assert rule.check == "separation" and rule.threshold_dbu == 200
    assert rule.layer == RPM and rule.other_layer == POLY
    assert rule.derived_layer is None
    assert rule.scope == "rpm"
    assert rule.provenance.rule_id == "rpm.7"
    assert rule.provenance.source_path == "sky130/klayout/sky130.lydrc"


# rpm.3: rpm.enclosing(poly.and(poly_rs).and(psdm), 0.2, euclidian).
_BODY = kdb.Box(0, 0, 1000, 1000)
_DEFAULT_RPM = object()


def _resistor(rpm_box=_DEFAULT_RPM, *, body=_BODY, poly=None, with_psdm=True):
    """A poly-resistor body: ``body`` on poly and poly_rs, psdm 0.05um past
    it, and rpm enclosing the body by ``rpm_box`` (0.2um on every side unless
    given; ``None`` draws no marker)."""
    boxes = [(POLY, poly or body), (POLY_RS, body)]
    if with_psdm:
        boxes.append((PSDM, body.enlarged(50, 50)))
    if rpm_box is not None:
        box = body.enlarged(200, 200) if rpm_box is _DEFAULT_RPM else rpm_box
        boxes.append((RPM, box))
    return boxes


@pytest.mark.parametrize(
    ("rpm_box", "expected"),
    [
        (kdb.Box(-200, -200, 1150, 1200), 1),  # 0.15um on the right only
        (kdb.Box(-199, -199, 1199, 1199), 4),  # 0.199um everywhere
        (kdb.Box(-200, -200, 1200, 1200), 0),  # 0.2um everywhere
    ],
)
def test_rpm_must_enclose_the_resistor_body_by_020um(tmp_path, rpm_box, expected):
    assert (
        _count(
            _write(tmp_path, f"rpm3_{rpm_box.right}", _resistor(rpm_box)),
            RPM_ENCLOSURE_RULE,
        )
        == expected
    )


def test_body_that_escapes_rpm_is_reported(tmp_path):
    """The engine's escape term, additive to the edge pairs: the part of the
    body beyond rpm is one polygon finding under the same rule id."""
    path = _write(tmp_path, "rpm3_escape", _resistor(kdb.Box(-200, -200, 900, 1200)))
    report = run_drc(path, "sky130")

    findings = [v for v in report["violations"] if v["rule"] == RPM_ENCLOSURE_RULE]
    assert [v["polygon"] for v in findings] == [
        [[900, 0], [900, 1000], [1000, 1000], [1000, 0]]
    ]
    assert RPM_ENCLOSURE_RULE in report["coverage"]["checked"]


def test_whole_polygon_deviation_is_declared_in_coverage(tmp_path):
    report = run_drc(_write(tmp_path, "rpm3_declared", _resistor()), "sky130")

    assert report["coverage"]["approximated_rules"] == [
        {
            "rule": RPM_ENCLOSURE_RULE,
            "class": "whole_polygon_selection",
            "description": (
                "the source operand is poly & poly_rs & psdm, a clip; this deck "
                "measures the whole poly_rs & psdm polygons that touch poly, so "
                "a poly_rs shape reaching past its poly is held to the rpm "
                "enclosure there too (strict)"
            ),
        }
    ]


def test_poly_rs_without_psdm_is_not_a_resistor_operand(tmp_path):
    """The source operand is the three-way intersection: a poly_rs shape no
    psdm covers (an n+ ESD resistor in sky130_fd_io) is outside the rule."""
    report = run_drc(
        _write(
            tmp_path,
            "rpm3_nopsdm",
            _resistor(kdb.Box(-150, -150, 1150, 1150), with_psdm=False),
        ),
        "sky130",
    )

    assert report["rule_counts"].get(RPM_ENCLOSURE_RULE, 0) == 0


def test_poly_rs_without_poly_is_not_a_resistor_operand(tmp_path):
    path = _write(
        tmp_path,
        "rpm3_nopoly",
        _resistor(kdb.Box(-150, -150, 1150, 1150), poly=kdb.Box(5000, 0, 6000, 1000)),
    )

    assert _count(path, RPM_ENCLOSURE_RULE) == 0


def test_ordinary_poly_under_rpm_is_not_a_resistor_operand(tmp_path):
    boxes = [
        (POLY, _BODY),
        (RPM, _BODY.enlarged(150, 150)),
        (PSDM, _BODY.enlarged(50, 50)),
    ]

    report = run_drc(_write(tmp_path, "rpm3_plain", boxes), "sky130")

    assert report["rule_counts"].get(RPM_ENCLOSURE_RULE, 0) == 0


def test_urpm_marked_resistor_is_outside_rpm_3(tmp_path):
    """The source reads rpm (86/20) only. An xhigh resistor under urpm is
    checked nowhere by rpm.3, even with rpm drawn elsewhere in the layout."""
    boxes = [(URPM if layer == RPM else layer, box) for layer, box in _resistor()]
    boxes.append((RPM, kdb.Box(10000, 0, 12000, 2000)))

    assert _count(_write(tmp_path, "rpm3_urpm", boxes), RPM_ENCLOSURE_RULE) == 0


def test_partly_marked_poly_rs_is_measured_whole(tmp_path):
    """The one deviation from the source, strict on purpose: the source clips
    the operand to poly; this deck measures the whole poly_rs & psdm polygon
    touching poly, so a poly_rs shape reaching past its poly is held to the
    enclosure there too."""
    boxes = _resistor(
        kdb.Box(-200, -200, 700, 1200),
        body=kdb.Box(0, 0, 1000, 1000),
        poly=kdb.Box(0, 0, 500, 1000),
    )

    assert _count(_write(tmp_path, "rpm3_whole", boxes), RPM_ENCLOSURE_RULE) == 1


def test_rpm_enclosure_rule_cites_rpm_3():
    (rule,) = [r for r in get_deck("sky130") if r.id == RPM_ENCLOSURE_RULE]

    assert rule.check == "enclosed" and rule.threshold_dbu == 200
    assert rule.layer == POLY_RS and rule.other_layer == RPM
    derived = rule.derived_layer
    assert derived is not None
    assert derived.base == POLY_RS and derived.intersect_with == PSDM
    assert derived.mode == "sized_intersection" and derived.sized_by_um == 0.0
    assert derived.context == "near" and derived.context_layers == (POLY,)
    assert derived.context_sized_by_um == 0.0
    assert rule.scope == "rpm"
    assert rule.provenance.rule_id == "rpm.3"
    assert rule.provenance.source_path == "sky130/klayout/sky130.lydrc"
    assert [a["class"] for a in rule.approximations] == ["whole_polygon_selection"]


@pytest.fixture()
def pdk_root(tmp_path):
    root = tmp_path / "pdk_install"
    make_install(root, "sky130A", assets=())
    return root


@pytest.mark.parametrize("flavor", ["high", "xhigh"])
def test_generated_precision_resistor_meets_rpm_3_and_rpm_7(tmp_path, pdk_root, flavor):
    """`klt gen res_array` draws the body's poly_rs under rpm (high) or urpm
    (xhigh) with 0.2um to spare: neither new rule fires on its output."""
    output = tmp_path / f"res_{flavor}.gds"
    generate(
        {
            "generator": "res_array",
            "pdk": {"variant": "sky130A", "root": str(pdk_root)},
            "params": {"flavor": flavor, "num": 2, "dummy": 0},
            "options": {"output": str(output)},
        }
    )

    report = run_drc(str(output), "sky130")

    assert report["rule_counts"].get(RPM_ENCLOSURE_RULE, 0) == 0, report["rule_counts"]
    assert report["rule_counts"].get(RPM_POLY_RULE, 0) == 0, report["rule_counts"]


@pytest.mark.parametrize("rule_id", ["capm.8", "rpm.3", "rpm.7"])
def test_transcribed_rules_leave_the_unmodeled_list(rule_id):
    assert rule_id not in get_unmodeled_rules("sky130")
    assert rule_id in {r.provenance.rule_id for r in get_deck("sky130") if r.provenance}


@pytest.mark.parametrize("rule_id", ["poly.9", "licon.1b/c", "hvnwell.8"])
def test_compound_rules_stay_disclosed(rule_id):
    assert rule_id in get_unmodeled_rules("sky130")


# Why poly.9 and hvnwell.8 are not transcribed with the engine's own
# "separation" primitive: the legacy sky130A.lydrc expressions pair a clipped
# fragment with a layer that contains its parent shape, and KLayout's default
# edge shielding then suppresses every pair. Each expression below reports
# nothing on its textbook violation, and reports it once shielding is off.
def test_legacy_poly9_expression_reports_nothing_under_default_shielding():
    resistor = kdb.Region(kdb.Box(0, 0, 1000, 1000))
    poly = resistor + kdb.Region(kdb.Box(1400, 0, 2400, 1000))  # 0.40um away
    rpm = kdb.Region(kdb.Box(-100, -100, 1100, 1100))

    fragment = poly & rpm
    assert fragment.count() == 1
    assert fragment.separation_check(poly, 480).count() == 0
    assert fragment.separation_check(poly, 480, shielded=False).count() == 1


def test_legacy_hvnwell8_expression_reports_nothing_under_default_shielding():
    hvi = kdb.Region(kdb.Box(0, 0, 4500, 5000))
    hv_well = kdb.Region(kdb.Box(1000, 1000, 3000, 3000))
    nwell = hv_well + kdb.Region(kdb.Box(4990, 1000, 6000, 3000))  # 1.99um away

    fragment = hvi & nwell
    assert fragment.separation_check(nwell, 2000).count() == 0
    assert fragment.separation_check(nwell, 2000, shielded=False).count() == 1
    # Two HV wells 1.99um apart under one hvi are missed the same way.
    wide = kdb.Region(kdb.Box(0, 0, 8000, 5000))
    peers = hv_well + kdb.Region(kdb.Box(4990, 1000, 7000, 3000))
    assert (wide & peers).separation_check(peers, 2000).count() == 0
