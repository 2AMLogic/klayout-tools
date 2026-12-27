"""Which block an ``END name`` closes and which token is a keyword, in the LEF
header reader (:mod:`klayout_tools.lef_blocks`, issue #11123)."""

from __future__ import annotations

import pytest

from klayout_tools.lef_header import parse_lef_header, parse_lef_macro_pin_ports
from klayout_tools.place_and_route_split_cuts import diagnose_split_cuts
from test_place_and_route_split_cuts import _connect, _tech_lef


def _with_nondefault_rule(name: str) -> str:
    """The split-cut deck plus a rule holding a via and two layer overrides."""
    rule = (
        f"NONDEFAULTRULE {name}\n"
        "  VIA wideVia LAYER Metal2 ; RECT 0 0 1 1 ; END wideVia\n"
        "  LAYER Metal2 WIDTH 1.0 ; SPACING 0.5 ; END Metal2\n"
        "  LAYER Metal3 WIDTH 0.9 ; SPACING 0.4 ; END Metal3\n"
        "  USEVIA V12 ;\n"
        f"END {name}\n"
    )
    return _tech_lef().replace("END LIBRARY", f"{rule}END LIBRARY")


@pytest.mark.parametrize("name", ["Wide", "Metal2", "wideVia"])
def test_a_nested_block_named_like_its_rule_does_not_close_the_rule(name):
    """Renaming a nondefault rule must change neither the physical layers nor
    what is diagnosed from them."""
    renamed, plain = _with_nondefault_rule(name), _tech_lef()
    connects = [_connect(width_um=0.1)]

    assert parse_lef_header(renamed)["layers"] == parse_lef_header(plain)["layers"]
    diagnostics = diagnose_split_cuts(connects, renamed)
    assert diagnostics == diagnose_split_cuts(connects, plain)
    assert [stack["status"] for stack in diagnostics[0]["stacks"]] == ["overlap"] * 2


def test_a_pin_named_like_its_macro_does_not_close_the_macro():
    text = "".join(
        ["MACRO VDD\n"]
        + [
            f"  PIN {pin}\n    USE {use} ;\n    PORT\n      LAYER M1 ;\n"
            f"        RECT 0 0 1 1 ;\n    END\n  END {pin}\n"
            for pin, use in (("VDD", "POWER"), ("VSS", "GROUND"))
        ]
        + ["  SIZE 2 BY 3 ;\nEND VDD\n"]
    )

    (macro,) = parse_lef_header(text)["macros"]

    assert [(pin["name"], pin["use"]) for pin in macro["pins"]] == [
        ("VDD", "POWER"),
        ("VSS", "GROUND"),
    ]
    assert macro["width_um"] == 2.0
    assert set(parse_lef_macro_pin_ports(text)["VDD"]) == {"VDD", "VSS"}


def test_a_keyword_is_read_only_where_a_statement_starts():
    """A statement starts after a `;`, a nameless opening or a block's `END`;
    the same word anywhere else is an argument or a name."""
    header = parse_lef_header(
        "UNITS DATABASE MICRONS 1000 ; END UNITS\n"
        + "# A long comment block leaves as long a run of blank lines.\n" * 100
        + "MANUFACTURINGGRID 0.005 ;\n"
        "LAYER M1 MINIMUMCUT 2 WIDTH 0.7 ; TYPE ROUTING ; WIDTH 0.1 ; END M1\n"
        "MACRO m\n"
        "  PIN A\n"
        "    PROPERTY\n"
        "port-count 2 ;\n"
        "  END A\n"
        "  PIN B\n"
        "    PORT LAYER M1 ; END USE SIGNAL ;\n"
        "  END B\n"
        "  OBS END SIZE 1 BY 2 ;\n"
        "END m\n"
    )

    assert header["database_microns"] == 1000
    assert header["manufacturing_grid_um"] == 0.005
    assert header["layers"][0]["width_um"] == 0.1
    (macro,) = header["macros"]
    assert [(pin["use"], pin["has_port"]) for pin in macro["pins"]] == [
        (None, False),
        ("SIGNAL", True),
    ]
    assert (macro["width_um"], macro["height_um"]) == (1.0, 2.0)
