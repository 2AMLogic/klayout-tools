"""``klt gen-compose`` must not draw a via cut the deck's own plate rules forbid
(issue #9658).

A MiM capacitor's bottom plate is ``met3`` and its top plate ``capm``. sky130's
``capm.enclosing.via3.1`` / ``capm.separation.via3.1`` hold a ``via3`` cut 0.14um
away from a ``capm`` edge (or well inside it), so a via-drop that lands its
met3-met4 cut on the narrow ``met3`` strip a cap leaves uncovered drew a cut
``klt drc`` rejected while the leg still reported ``routed: true`` with an empty
``warnings[]``: every landing check at compose time compared metal against
metal, and none consulted a rule that relates a cut to a plate layer.

The ``compose()`` tests reduce that report to its essential shape: block ``cap``
draws a bottom plate and a top plate and reports its bottom-plate terminal on the
strip left of the top plate; block ``pad`` is a met4 pad; one net joins them. On
met4 (``metal5``) the ladder lands a met3-met4 cut on the strip; on met2
(``metal3``) it needs a met2-met3 cut, which no ``capm`` rule names. The unit
tests pin the deck lookup, and a parity test holds the compose-time verdict to
``klt drc``'s on the same stream, so the rejection is checked against the
violation it claims rather than against a second copy of the threshold.
"""

from __future__ import annotations

import klayout.db as kdb
import pytest

from helpers.drc_verdicts import assert_transcribed_rules_pass
from helpers.pdk_install_fixtures import pdk_isolation as pdk_isolation
from klayout_tools.decks import get_deck, get_nominal_dbu
from klayout_tools.drc import run_drc
from klayout_tools.gen_compose import compose
from klayout_tools.gen_compose_via_cuts import (
    _insert_via_cuts,
    cut_plate_rules_for_layer,
    own_via_cut_plate_reason,
    via_cut_plate_violation_um,
    via_drop_cut_side_um,
)

pytestmark = pytest.mark.usefixtures("pdk_isolation")

MET3 = (70, 20)
MET4 = (71, 20)
CAPM = (89, 44)
VIA3 = (70, 44)

#: The met3 bottom plate, the top plate it carries and the terminal on its
#: bottom strip (um). The strip is `PLATE[0] .. CAPM_BOX[0]` wide; the cut a
#: terminal at `STRIP_PORT_X` draws is 0.2um square, so its gap to the top
#: plate is `CAPM_BOX[0] - STRIP_PORT_X - 0.1`.
PLATE = (0.0, 0.0, 10.0, 10.0)
CAPM_BOX = (0.40, 0.5, 9.5, 9.5)
STRIP_PORT_X = 0.20

PAD_BOX = (0.0, 0.0, 1.2, 1.2)


def _write_block(tmp_path, name, shapes, port, bbox):
    """A hand-drawn block's ``generator_report`` plus its GDS.

    ``shapes`` is ``[(layer, (x0, y0, x1, y1))]`` in um; ``port`` is
    ``(name, layer, (x, y), direction_deg, width_um)``.
    """
    layout = kdb.Layout()
    layout.dbu = 0.001
    cell = layout.create_cell(name)
    for (layer, datatype), rect in shapes:
        cell.shapes(layout.layer(layer, datatype)).insert(
            kdb.DBox(*rect).to_itype(layout.dbu)
        )
    port_name, (layer, datatype), (x, y), direction, width = port
    path = tmp_path / f"{name}.gds"
    layout.write(str(path))
    x0, y0, x1, y1 = bbox
    return {
        "generator": "gen-compose",
        "cell_name": name,
        "gds_path": str(path),
        "bbox_um": {"x0": x0, "y0": y0, "x1": x1, "y1": y1},
        "ports": [
            {
                "name": port_name,
                "x_um": x,
                "y_um": y,
                "width_um": width,
                "direction_deg": direction,
                "layer": {"layer": layer, "datatype": datatype},
            }
        ],
    }


def _cap_block(tmp_path, *, capm_box=CAPM_BOX, port_x=STRIP_PORT_X, direction=180):
    return _write_block(
        tmp_path,
        "cap",
        [(MET3, PLATE), (CAPM, capm_box)],
        ("BOT", MET3, (port_x, 5.0), direction, 0.3),
        PLATE,
    )


def _pad_block(tmp_path):
    return _write_block(
        tmp_path,
        "pad",
        [(MET4, PAD_BOX)],
        ("P", MET4, (0.6, 0.6), 180, 1.0),
        PAD_BOX,
    )


def _compose(tmp_path, cap_report, route_role):
    (tmp_path / "pdk" / "sky130A" / "libs.tech").mkdir(parents=True)
    output = tmp_path / "top.gds"
    request = {
        "pdk": {"variant": "sky130A", "root": str(tmp_path / "pdk")},
        "blocks": [
            {"id": "cap", "generator_report": cap_report},
            {"id": "pad", "generator_report": _pad_block(tmp_path)},
        ],
        "placement": {
            "strategy": "explicit",
            "order": ["cap", "pad"],
            "origins_um": {"cap": {"x": 0.0, "y": 0.0}, "pad": {"x": 16.0, "y": 0.0}},
        },
        "connectivity": [
            {
                "net": "N",
                "pins": [
                    {"block": "cap", "port": "BOT"},
                    {"block": "pad", "port": "P"},
                ],
                "layer_role": route_role,
            }
        ],
        "routing": {"layer_role": route_role, "width_um": 0.3},
        "options": {"cell_name": "top", "output": str(output)},
    }
    return compose(request, request_dir=str(tmp_path)), output


def _assert_routed_and_drc_clean(report, output):
    assert report["unrouted_nets"] == []
    assert report["nets"][0]["routed"] is True
    assert report["warnings"] == []
    drc_report = run_drc(str(output), "sky130")
    assert_transcribed_rules_pass(drc_report)


# --------------------------------------------------------------------------- #
# compose(): the reduced report
# --------------------------------------------------------------------------- #


def test_a_cut_beside_a_plate_is_reported_unrouted_naming_the_rule(tmp_path):
    report, _ = _compose(tmp_path, _cap_block(tmp_path), "metal5")

    assert report["unrouted_nets"] == ["N"]
    assert report["nets"][0]["routed"] is False
    reason = report["nets"][0]["legs"][0]["reason"]
    # The rule that fires, the plate it names, the cut layer, the distance --
    # the cut's right edge is 0.1um from the top plate's left edge.
    assert "'capm.separation.via3.1'" in reason
    assert "(89, 44)" in reason
    assert "(70, 44)" in reason
    assert "within 0.1um" in reason
    assert "0.14um" in reason
    assert "from below" in reason  # the way out is named


def test_the_same_leg_on_the_lower_plane_composes_and_stays_drc_clean(tmp_path):
    # `metal3` is met2: the ladder needs the met2-met3 cut (69/44), which no
    # `capm` rule names.
    report, output = _compose(tmp_path, _cap_block(tmp_path), "metal3")

    _assert_routed_and_drc_clean(report, output)


def test_a_cut_clear_of_the_plate_still_routes_clean(tmp_path):
    # The top plate starts 0.8um in: the cut's gap to it is 0.5um, far over the
    # rule's 0.14um.
    cap = _cap_block(tmp_path, capm_box=(0.8, 0.5, 9.5, 9.5))
    report, output = _compose(tmp_path, cap, "metal5")

    _assert_routed_and_drc_clean(report, output)


def test_a_cut_enclosed_by_the_plate_still_routes_clean(tmp_path):
    # The terminal sits under the top plate, ~5um from every capm edge: the
    # via3 lands inside capm with the enclosure the rule asks for.
    cap = _cap_block(tmp_path, port_x=5.0, direction=0)
    report, output = _compose(tmp_path, cap, "metal5")

    _assert_routed_and_drc_clean(report, output)


# --------------------------------------------------------------------------- #
# The deck lookup
# --------------------------------------------------------------------------- #


def test_the_lookup_reads_each_threshold_from_the_deck():
    rules = cut_plate_rules_for_layer("sky130A", VIA3)

    assert [(rule.rule_id, rule.check, rule.plate) for rule in rules] == [
        ("capm.enclosing.via3.1", "enclosing", CAPM),
        ("capm.separation.via3.1", "separation", CAPM),
    ]
    deck = {rule.id: rule for rule in get_deck("sky130")}
    for rule in rules:
        expected = deck[rule.rule_id].threshold_dbu * get_nominal_dbu("sky130")
        assert rule.threshold_um == pytest.approx(expected)
    # Each cut layer reads its own rules: via4 holds capm2 to 0.2um, not 0.14um.
    assert {
        r.rule_id: r.threshold_um
        for r in cut_plate_rules_for_layer("sky130A", (71, 44))
    } == {
        "capm2.enclosing.via4.1": pytest.approx(0.2),
        "capm2.separation.via4.1": pytest.approx(0.2),
    }


def test_the_lookup_finds_sg13g2s_own_mim_rule():
    # No per-PDK literal in the check: whichever deck the variant resolves to
    # supplies the rules, sg13g2's `MIM` enclosure of `TopVia1` included.
    (rule,) = cut_plate_rules_for_layer("ihp-sg13g2", (125, 0))

    assert (rule.rule_id, rule.check, rule.plate) == (
        "mim.enclosing.topvia1.1",
        "enclosing",
        (36, 0),
    )
    assert rule.threshold_um == pytest.approx(0.36)


@pytest.mark.parametrize(
    ("variant", "cut_layer"),
    [
        # A cut no plate rule names.
        ("sky130A", (69, 44)),
        ("ihp-sg13g2", (19, 0)),
        ("gf180mcuC", (35, 0)),
        # Conductor enclosure rules (`diff`/`poly`/`tap.enclosing.licon.1`,
        # `met3.enclosing.via3`) are the landing pads' business, not a plate's.
        ("sky130A", (66, 44)),
        # Nothing to resolve.
        ("sky130A", None),
        ("not-a-pdk", VIA3),
    ],
)
def test_a_cut_no_plate_rule_names_has_no_plate_rules(variant, cut_layer):
    assert cut_plate_rules_for_layer(variant, cut_layer) == ()


def test_a_deck_without_plate_rules_never_reads_block_geometry():
    def reads_geometry(*_args, **_kwargs):
        raise AssertionError("block geometry read for a cut no plate rule names")

    drop = {"block_id": "b", "via_layer": (69, 44), "x_um": 1.0, "y_um": 1.0}

    assert own_via_cut_plate_reason([drop], "sky130A", reads_geometry) is None


def test_a_drop_without_a_block_or_a_plate_in_its_block_is_not_rejected():
    anonymous = {"via_layer": VIA3, "x_um": 0.2, "y_um": 5.0}
    plateless = {"block_id": "b", "via_layer": VIA3, "x_um": 0.2, "y_um": 5.0}

    # `own_block_layer_geometry` answers None for a block drawing nothing there.
    assert (
        own_via_cut_plate_reason([anonymous, plateless], "sky130A", lambda *_: None)
        is None
    )


# --------------------------------------------------------------------------- #
# Parity with klt drc
# --------------------------------------------------------------------------- #

_DBU = 0.001
_PARITY_CAPM = CAPM_BOX
_PARITY_RULES = cut_plate_rules_for_layer("sky130A", VIA3)


def _parity_drop(x_um, y_um, array=None):
    drop = {"block_id": "b", "via_layer": VIA3, "x_um": x_um, "y_um": y_um}
    if array is not None:
        drop["array"] = array
    return drop


def _compose_time_verdict(drop):
    """``{rule id: distance}`` of every plate rule this drop breaks."""
    plate = kdb.Region(kdb.DBox(*_PARITY_CAPM).to_itype(_DBU))
    plate.merge()
    geometry = {"region": plate, "dbu": _DBU}
    cut_side_um = via_drop_cut_side_um("sky130A", VIA3)
    verdict = {}
    for rule in _PARITY_RULES:
        distance = via_cut_plate_violation_um(
            drop, cut_side_um, geometry, rule, _insert_via_cuts
        )
        if distance is not None:
            verdict[rule.rule_id] = distance
    return verdict


def _drc_verdict(tmp_path, drop):
    """The plate rules ``klt drc`` flags on a stream drawing the same cut(s)."""
    layout = kdb.Layout()
    layout.dbu = _DBU
    top = layout.create_cell("top")
    top.shapes(layout.layer(*CAPM)).insert(kdb.DBox(*_PARITY_CAPM).to_itype(_DBU))
    half = int(round(via_drop_cut_side_um("sky130A", VIA3) / 2.0 / _DBU))
    _insert_via_cuts(
        top.shapes(layout.layer(*VIA3)),
        drop,
        int(round(drop["x_um"] / _DBU)),
        int(round(drop["y_um"] / _DBU)),
        half,
        _DBU,
    )
    path = tmp_path / "parity.gds"
    layout.write(str(path))
    report = run_drc(
        str(path), "sky130", top="top", rules=[r.rule_id for r in _PARITY_RULES]
    )
    return {violation["rule"] for violation in report["violations"]}


@pytest.mark.parametrize(
    ("label", "drop", "violates"),
    [
        ("far outside", _parity_drop(-0.2, 5.0), False),
        ("gap 0.15", _parity_drop(0.15, 5.0), False),
        ("gap exactly 0.14", _parity_drop(0.16, 5.0), False),
        ("gap 0.13", _parity_drop(0.17, 5.0), True),
        ("gap 0.01", _parity_drop(0.29, 5.0), True),
        ("touching the edge", _parity_drop(0.30, 5.0), True),
        ("straddling the edge", _parity_drop(0.40, 5.0), True),
        ("enclosure 0.13", _parity_drop(0.63, 5.0), True),
        ("enclosure exactly 0.14", _parity_drop(0.64, 5.0), False),
        ("deep inside", _parity_drop(4.0, 5.0), False),
        ("diagonal past a corner", _parity_drop(0.25, 0.38), True),
        ("diagonal just clear of a corner", _parity_drop(0.2, 0.3), False),
        # A label-derived port's cut array is measured whole, not by its
        # centre: both arrays' centre cut is 0.5um or more from the plate, so
        # only the cut nearest the edge (0.1um away, then 0.2um) decides.
        (
            "array whose end cut is 0.1um from the plate",
            _parity_drop(-0.2, 5.0, {"rows": 1, "cols": 3, "pitch_um": 0.4}),
            True,
        ),
        (
            "array whose end cut is 0.2um from the plate",
            _parity_drop(-0.3, 5.0, {"rows": 1, "cols": 3, "pitch_um": 0.4}),
            False,
        ),
    ],
)
def test_the_compose_time_verdict_is_what_klt_drc_says(tmp_path, label, drop, violates):
    verdict = _compose_time_verdict(drop)

    # Each case states what it must be, so none can pass by both sides being
    # empty; then the two verdicts must agree rule for rule.
    assert bool(verdict) is violates, label
    assert set(verdict) == _drc_verdict(tmp_path, drop), label
