"""``decks/asap7_plain_limits``: ASAP7's transcribed plain limits (#9447).

ASAP7's DRC is a KLayout DRC-DSL script, so it has no curated ``DrcRule``
table for a consumer to read a layer's own thresholds from.
:data:`~klayout_tools.decks.asap7_plain_limits.PLAIN_LIMITS` transcribes the
plain minimum area, width and spacing the script states for its routed
metals, and ``place_and_route_min_area_limits`` serves them to ``klt
place-and-route``'s minimum-area repair.

The table is a transcription, not a reader, so the parity tests here are
what keep it honest: they parse the ``*.A.1`` / ``*.W.1`` / ``*.S.*`` lines
of ``decks/asap7.drc`` and fail on any drift in a layer number or a
threshold, in either file. Static only -- no binary, no PDK.
"""

from __future__ import annotations

import re

import pytest

from klayout_tools.decks.asap7_plain_limits import (
    NOMINAL_DBU_UM,
    PLAIN_LIMITS,
    Asap7PlainLimit,
)
from klayout_tools.decks.asap7_rules import DECK_PATH, RULE_IDS
from klayout_tools.decks.plain_rules import script_deck_limits

#: The deck's own dbu (``asap7.lyt``): 0.25 nm, the unit the table is
#: transcribed in.
DBU = 0.00025

M1 = (19, 0)

_DECK_LAYER_RE = re.compile(r"^(\w+)\s*=\s*input\((\d+),\s*(\d+)\)", re.M)
_FAMILY_RE = re.compile(
    r"^\{(?P<names>[^}]*)\}\.each do \|name,[^|]*\|\n(?P<body>.*?)^end$", re.M | re.S
)
_OUTPUT_RE = re.compile(
    r'^(?P<call>[^\n]+?)\s*\.output\("#\{name\}\.(?P<suffix>[A-Z]\.\d+)",'
    r'\s*"(?P<desc>[^"]*)"\)',
    re.M,
)
_NM_RE = re.compile(r"(\d+(?:\.\d+)?)\.nm")
_NM2_RE = re.compile(r"nm2\((\d+)\)")


def _nm(value: float) -> int:
    """Nanometres at the DRM's 1x drawing scale -> database units."""
    return round(value / 1000.0 / DBU)


def _nm2(value: float) -> int:
    return round(value / 1000.0 / 1000.0 / DBU / DBU)


def _deck_metal_floors() -> dict[str, dict]:
    """``{"M1": {"layer": (19, 0), "table": "Table 3.12.1", "area": 504,
    "width": 18, "space": 31}, ...}`` for every routed metal one of the
    deck's ``{ "M1" => m1, ... }.each do |name, m|`` loops gives an
    ``#{name}.A.1`` output. Each threshold is the literal before its
    ``.output``, not the description's prose: the ``*.A.1`` area from
    ``nm2(...)``, the ``*.W.1`` width and every ``*.S.*`` spacing from the
    first ``nm`` argument of the call (``space`` being the largest of them).
    """
    text = DECK_PATH.read_text(encoding="utf-8")
    inputs = {
        var: (int(layer), int(datatype))
        for var, layer, datatype in _DECK_LAYER_RE.findall(text)
    }
    floors: dict[str, dict] = {}
    for block in _FAMILY_RE.finditer(text):
        names = tuple(re.findall(r'"(\w+)"\s*=>', block["names"]))
        if not all(name.startswith("M") for name in names):
            continue
        for name in names:
            outputs = list(_OUTPUT_RE.finditer(block["body"]))
            if not any(output["suffix"] == "A.1" for output in outputs):
                continue
            thresholds: dict[str, float] = {}
            table = None
            for output in outputs:
                suffix = output["suffix"]
                if suffix[0] not in "WAS":
                    continue
                literal = _NM2_RE if suffix == "A.1" else _NM_RE
                found = literal.search(output["call"])
                assert found, f"{name}.{suffix} states no literal threshold"
                thresholds[suffix] = float(found.group(1))
                if suffix == "A.1":
                    table = re.match(r"(Table [\d.]+):", output["desc"]).group(1)
            spacings = [value for rule, value in thresholds.items() if rule[0] == "S"]
            assert "W.1" in thresholds and spacings, name
            floors[name] = {
                "layer": inputs[name.lower()],
                "table": table,
                "area": thresholds["A.1"],
                "width": thresholds["W.1"],
                "space": max(spacings),
            }
    return floors


def test_the_table_is_the_deck_scripts_own_numbers():
    """Every entry's layer number, DRM table, ``*.A.1`` area, ``*.W.1``
    width and largest ``*.S.*`` spacing are the script's own, converted at
    the dbu the script is drawn in, and its area id is a declared rule. A
    threshold or layer number edited in the deck without a matching edit in
    the table -- or the reverse -- fails here."""
    deck = _deck_metal_floors()
    assert NOMINAL_DBU_UM == DBU
    assert [entry.area_rule for entry in PLAIN_LIMITS] == [
        "M1.A.1",
        "M2.A.1",
        "M3.A.1",
        "M8.A.1",
        "M9.A.1",
    ]
    for entry in PLAIN_LIMITS:
        assert entry.area_rule in RULE_IDS
        script = deck[entry.area_rule.removesuffix(".A.1")]
        assert entry.layer == script["layer"], entry.area_rule
        assert entry.table == script["table"], entry.area_rule
        assert entry.area_dbu2 == _nm2(script["area"]), entry.area_rule
        assert entry.width_dbu == _nm(script["width"]), entry.area_rule
        assert entry.space_dbu == _nm(script["space"]), entry.area_rule


def test_the_script_states_an_area_rule_for_exactly_the_table_metals():
    """M4-M7 are routed metals with no ``*.A.1`` line in the script (Tables
    3.14 / 3.16 are width, spacing and grid rules only), so their absence
    from the table is the deck's own scope. A future ``M4.A.1`` -- or any
    other routed metal gaining an area rule -- fails here until the table,
    and with it the repair pass, carries it."""
    deck = _deck_metal_floors()
    assert set(deck) == {entry.area_rule.removesuffix(".A.1") for entry in PLAIN_LIMITS}
    assert {f"M{number}" for number in range(1, 10)} - set(deck) == {
        "M4",
        "M5",
        "M6",
        "M7",
    }


@pytest.mark.parametrize(
    "zero",
    [(0, 72, 124), (8064, 0, 124), (8064, 72, 0)],
    ids=["area", "width", "space"],
)
def test_a_plain_limit_refuses_a_zero_floor(zero):
    """The min-area repair's patch checks are only as strict as the width
    and spacing floors it is handed: at zero they accept a patch one
    database unit wide and one database unit from a neighbour. A
    transcription that omits any of the three floors is refused at
    construction rather than discovered as a ``*.W.1`` / ``*.S.*``
    violation on a repaired block."""
    with pytest.raises(ValueError, match="M1.A.1: a plain limit needs a positive"):
        Asap7PlainLimit(M1, "M1.A.1", "Table 3.12.1", *zero)


def test_the_table_is_served_for_the_script_deck_only():
    assert script_deck_limits("asap7") == (NOMINAL_DBU_UM, PLAIN_LIMITS)
    assert script_deck_limits("sky130") is None
    assert script_deck_limits("not-a-real-pdk") is None
