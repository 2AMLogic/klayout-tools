"""sky130 ``licon.15``: the npc enclosure of a poly licon (issue #11397).

``sky130A.lydrc`` line 392 (open_pdks ``f6eeac7d``),
``npc.enclosing(licon.and(poly), 0.1, euclidian)``, transcribed as the
``operand_enclosed`` rule ``licon.enclosed.npc.1`` over ``licon & poly``.
Each fixture names the source predicate it exercises; the generator side
(every ``klt gen`` poly contact capped) is ``tests/test_gen_res_array_npc.py``
and ``tests/test_gen_gate_port_npc.py``.
"""

from __future__ import annotations

import klayout.db as kdb
import pytest

from helpers.pdk_install_fixtures import pdk_isolation as pdk_isolation
from helpers.sky130_resistor_fixtures import (
    DIFF,
    INAPPLICABLE,
    NPC,
    POLY,
    POLY_LICON_RULE,
    outcomes,
    run_boxes,
    square,
)

pytestmark = pytest.mark.usefixtures("pdk_isolation")

_POLY_BODY = (POLY, kdb.Box(-200, -200, 400, 400))


@pytest.mark.parametrize(("by", "expected"), [(95, 4), (100, 0)])
def test_npc_encloses_a_poly_licon_by_01um(tmp_path, by, expected):
    """0.095 um -- the cifoutput growth -- is 5 nm short on all four sides;
    0.1 um is clean."""
    boxes = [square(0, 0), _POLY_BODY, (NPC, kdb.Box(-by, -by, 170 + by, 170 + by))]

    assert outcomes(tmp_path, f"licon15_{by}", boxes, [POLY_LICON_RULE]) == {
        POLY_LICON_RULE: ("checked", expected)
    }


@pytest.mark.parametrize(
    "npc", [None, kdb.Box(5000, 5000, 6000, 6000)], ids=["layer_absent", "elsewhere"]
)
def test_a_poly_licon_without_npc_is_reported(tmp_path, npc):
    """A missing ``npc`` is the zero-margin ``licon.18`` ("Npc must enclose
    poly_licon") and is reported whole under licon.15, which asks 0.1um:
    a cover absent from the stream is an empty region, not a skip."""
    boxes = [square(0, 0), _POLY_BODY]
    if npc is not None:
        boxes.append((NPC, npc))
    report = run_boxes(tmp_path, f"licon15_none_{npc is not None}", boxes)
    findings = [v for v in report["violations"] if v["rule"] == POLY_LICON_RULE]

    assert POLY_LICON_RULE in report["coverage"]["rules_checked"]
    assert [v["polygon"] for v in findings] == [
        [[0, 0], [0, 170], [170, 170], [170, 0]]
    ]


def test_partially_covered_poly_licon_is_reported(tmp_path):
    boxes = [square(0, 0), _POLY_BODY, (NPC, kdb.Box(-100, -100, 85, 270))]

    outcome = outcomes(tmp_path, "licon15_half", boxes, [POLY_LICON_RULE])

    assert outcome[POLY_LICON_RULE][0] == "checked"
    assert outcome[POLY_LICON_RULE][1] >= 1


@pytest.mark.parametrize(
    "name",
    ["isolated_npc", "diff_licon"],
)
def test_an_isolated_npc_and_a_diff_licon_are_not_poly_licon(tmp_path, name):
    """The operand is ``licon & poly``: an ``npc`` over poly with no licon
    (every transistor gate -- what the legacy ``licon.18`` line would report)
    and a licon on ``diff`` alone are both outside it, and with nothing to
    enclose the rule is inapplicable rather than clean."""
    isolated_npc = [_POLY_BODY, (NPC, kdb.Box(-100, -100, 270, 270))]
    diff_licon = [
        square(0, 0),
        (DIFF, kdb.Box(-200, -200, 400, 400)),
        (POLY, kdb.Box(5000, 0, 6000, 1000)),  # poly elsewhere, not under it
    ]
    boxes = {"isolated_npc": isolated_npc, "diff_licon": diff_licon}[name]

    assert outcomes(tmp_path, f"licon15_{name}", boxes, [POLY_LICON_RULE]) == {
        POLY_LICON_RULE: INAPPLICABLE
    }
