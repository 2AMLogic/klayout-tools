"""Scratch layouts for the sky130 precision-poly-resistor rules (#11358) and
the npc enclosure of a poly licon (#11397).

Shared by ``tests/test_drc_sky130_resistor_operand.py`` (the ``rpm`` rules
and deck registration) and ``tests/test_drc_sky130_licon_rules.py`` (the
``licon`` rules). Boxes are specified in nm and checked with ``run_drc``.
"""

from __future__ import annotations

import klayout.db as kdb

from klayout_tools.drc import run_drc

RPM, URPM, POLY, POLY_RS, PSDM = (86, 20), (79, 20), (66, 20), (66, 13), (94, 20)
NPC, LICON, DIFF = (95, 20), (66, 44), (65, 20)

PSDM_RULE, NPC_RULE, STRADDLE_RULE = (
    "poly_rs.enclosed.psdm.1",  # rpm.4
    "poly_rs.enclosed.npc.1",  # rpm.5
    "rpm.straddle.poly.1",  # rpm.8
)
SHORT_EDGE_RULE, SLOT_RULE, OTHER_LICON_RULE, POLY_LICON_RULE = (
    "licon.slot_edge.space.1",  # licon.2b
    "licon.slot.separation.1",  # licon.2c
    "licon.slot.separation.licon.1",  # licon.2d
    "licon.enclosed.npc.1",  # licon.15
)
SLOT_RULES = (SHORT_EDGE_RULE, SLOT_RULE, OTHER_LICON_RULE)
NEW_RULES = (PSDM_RULE, NPC_RULE, STRADDLE_RULE, *SLOT_RULES, POLY_LICON_RULE)
LYDRC = "sky130/klayout/sky130.lydrc"
OPEN_PDKS_COMMIT = "f6eeac7dad085ffcc829ccfd721f7b4ce39edcf7"
#: No applicable operand geometry in the selected cells.
INAPPLICABLE = ("inapplicable", None)


def run_boxes(tmp_path, name, boxes, *, dbu=0.001, rules=None):
    """Check boxes specified in nm on a layout with the given database unit."""
    layout = kdb.Layout()
    layout.dbu = dbu
    top = layout.create_cell("TOP")
    for (layer, datatype), box in boxes:
        top.shapes(layout.layer(layer, datatype)).insert(
            box.to_dtype(0.001).to_itype(dbu)
        )
    path = tmp_path / f"{name}.gds"
    layout.write(str(path))
    return run_drc(str(path), "sky130", rules=rules)


def outcomes(tmp_path, name, boxes, rules):
    """``{rule: ("checked", count) | INAPPLICABLE}`` for one layout."""
    report = run_boxes(tmp_path, name, boxes)
    coverage = report["coverage"]
    assert set(rules) <= set(coverage["rules_checked"]) | {
        r["id"] for r in coverage["inapplicable"]
    }, "a rule landed in no coverage bucket"
    return {
        rule: (
            ("checked", report["rule_counts"].get(rule, 0))
            if rule in coverage["rules_checked"]
            else INAPPLICABLE
        )
        for rule in rules
    }


def slot(x, y, vertical=True):
    """A 0.19 x 2.0 um licon slot (``licon.1b``/``licon.1c``)."""
    if vertical:
        box = kdb.Box(x, y, x + 190, y + 2000)
    else:
        box = kdb.Box(x, y, x + 2000, y + 190)
    return (LICON, box)


def square(x, y):
    """An ordinary 0.17 um licon (``licon.1``)."""
    return (LICON, kdb.Box(x, y, x + 170, y + 170))


def resistor(cuts, poly_rs=None, marker=RPM):
    """``cuts`` on a poly body that carries ``poly_rs`` (the whole body unless
    given) and ``marker`` 0.2um out: the legacy resistor-licon predicate
    ``licon & poly.interacting(poly_rs) & rpm``."""
    body = kdb.Box()
    for _, box in cuts:
        body += box
    body = body.enlarged(300, 300)
    return [
        (POLY, body),
        (POLY_RS, body if poly_rs is None else poly_rs),
        (marker, body.enlarged(200, 200)),
        *cuts,
    ]


#: The deck ids of the seven transcribed rules -> source id, threshold, cover.
CASES = {
    PSDM_RULE: ("rpm.4", 110, PSDM),
    NPC_RULE: ("rpm.5", 95, NPC),
    STRADDLE_RULE: ("rpm.8", 0, POLY),
    SHORT_EDGE_RULE: ("licon.2b", 350, None),
    SLOT_RULE: ("licon.2c", 510, None),
    OTHER_LICON_RULE: ("licon.2d", 510, LICON),
    POLY_LICON_RULE: ("licon.15", 100, NPC),
}
