"""DEF ``PINS`` records as ``--def-pins`` reads them (issue #12590).

A record ``- out + NET u.out`` is one declared port with two spellings: the
NET name the declared set has always held, and the record name a DEF->GDS
merge draws on the pad. These cover the scan and the name matching on their
own; ``test_extract_def_pin_record_names.py`` and
``test_lvs_def_pin_promotion.py`` run them through an extraction.
"""

from __future__ import annotations

import copy

from klayout_tools import def_pin_declarations as pins
from klayout_tools import place_and_route
from klayout_tools.def_pin_declarations import DefPinNames

_DEF = """VERSION 5.8 ;
DESIGN top ;
PINS 5 ;
- in + NET in + DIRECTION INPUT + USE SIGNAL ;
- out + NET u.out + DIRECTION OUTPUT
  + USE SIGNAL ;
- clk
  + DIRECTION INPUT ;

- VDD + NET VDD + USE POWER ;
- VDD.extra1 + NET VDD + USE POWER ;
END PINS
NETS 1 ;
- ignored + NET not_a_pin ;
END NETS
END DESIGN
"""


def _read(tmp_path, text: str = _DEF) -> DefPinNames | None:
    path = tmp_path / "top.def"
    path.write_text(text)
    return place_and_route.def_pin_names(str(path))


def test_scan_keeps_net_names_and_the_record_names_that_differ(tmp_path):
    names = _read(tmp_path)

    assert names == frozenset({"in", "u.out", "clk", "VDD"})
    assert sorted(names) == ["VDD", "clk", "in", "u.out"]
    # Only a record named differently from its net adds a spelling; two
    # records on one net are one declaration.
    assert names.pin_names == {"VDD": ("VDD.extra1",), "u.out": ("out",)}


def test_public_parser_keeps_record_names_and_the_spef_parser_does_not(tmp_path):
    """``def_pin_names`` feeds ``--def-pins``; ``_def_pin_net_names`` feeds the
    post-route SPEF port list, which is spelled by net name alone."""
    path = tmp_path / "top.def"
    path.write_text(_DEF)

    extract_side = place_and_route.def_pin_names(str(path))
    spef_side = place_and_route._def_pin_net_names(str(path))

    assert extract_side.pin_names["u.out"] == ("out",)
    assert spef_side == extract_side
    assert type(spef_side) is frozenset


def test_scan_reports_none_when_no_port_is_recoverable(tmp_path):
    assert _read(tmp_path, "VERSION 5.8 ;\nEND DESIGN\n") is None
    assert _read(tmp_path, "PINS 0 ;\nEND PINS\n") is None
    assert place_and_route.def_pin_names(str(tmp_path / "missing.def")) is None
    assert place_and_route._def_pin_net_names(str(tmp_path / "missing.def")) is None


def test_record_names_survive_a_copy(tmp_path):
    """Options objects holding the set are copied between legs of a run."""
    names = _read(tmp_path)

    for clone in (copy.copy(names), copy.deepcopy(names)):
        assert clone == names
        assert clone.pin_names == names.pin_names


def test_a_net_name_is_never_another_records_second_spelling():
    """``- b + NET c`` beside a port whose net is ``b``: the label ``b`` is
    the port ``b``, not a spelling of ``c``."""
    names = DefPinNames({"b", "c"}, {"b": {"a"}, "c": {"b"}, "gone": {"x"}})

    # The records are kept as the DEF wrote them (a net the set lacks is
    # dropped); only the label lookup gives ``b`` to its own port.
    assert names.pin_names == {"b": ("a",), "c": ("b",)}
    assert pins.label_nets(names) == {"a": "b", "b": "b", "c": "c"}
    assert pins.match_promoted(names, ["b"]) == ({"b"}, set())


def test_match_counts_a_declaration_once_whichever_spelling_is_drawn(tmp_path):
    names = _read(tmp_path)

    matched, undeclared = pins.match_promoted(
        names, ["in", "Y,out", "out,u.out", "VDD.extra1", "A,Y", "probe"]
    )

    assert matched == {"in", "u.out", "VDD"}
    assert undeclared == {"A,Y", "probe"}


def test_plain_set_matches_by_its_own_names_only():
    """A ``--pins`` list or a replayed echo has no second spelling."""
    matched, undeclared = pins.match_promoted(frozenset({"u.out"}), ["out", "u.out,Y"])

    assert matched == {"u.out"}
    assert undeclared == {"out"}
    assert pins.label_nets(frozenset({"u.out"})) == {"u.out": "u.out"}


def test_prose_and_report_fields_name_the_record(tmp_path):
    names = _read(tmp_path)

    assert pins.describe(names, ["in", "u.out"]) == "in, u.out (pin out)"
    assert pins.spellings(names, ["u.out", "clk"]) == {"u.out", "out", "clk"}
    assert pins.pin_names_field(names) == {
        "pin_names": {"VDD": ["VDD.extra1"], "u.out": ["out"]}
    }
    # An ordinary DEF adds nothing to the report.
    assert pins.pin_names_field(frozenset({"in"})) == {}
    assert pins.pin_names_field(DefPinNames({"in"}, {"in": {"in"}})) == {}


def test_identity_covers_both_spellings(tmp_path):
    names = _read(tmp_path)

    assert pins.identity(None) is None
    assert pins.identity(frozenset({"b", "a"})) == {"nets": ["a", "b"]}
    assert pins.identity(names) == {
        "nets": ["VDD", "clk", "in", "u.out"],
        "pin_names": {"VDD": ["VDD.extra1"], "u.out": ["out"]},
    }


def test_replay_rebuilds_the_set_from_a_report():
    echo = frozenset({"in", "u.out"})

    rebuilt = pins.from_report(echo, {"pin_names": {"u.out": ["out"]}})

    assert rebuilt == echo
    assert rebuilt.pin_names == {"u.out": ("out",)}
    assert pins.from_report(None, {"pin_names": {"u.out": ["out"]}}) is None
    # No block, a block without the field, or a damaged field: the echo as is.
    for promotion in (None, {"declared": 2}, {"pin_names": {"u.out": "out"}}):
        assert pins.from_report(echo, promotion) is echo
    assert pins.from_report(echo, {"pin_names": {"u.out": [1]}}) is echo
