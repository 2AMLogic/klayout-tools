"""Which block an ``END name`` closes, which token is a keyword and what a
``PROPERTY`` statement hides, in the LEF header reader
(:mod:`klayout_tools.lef_blocks`, issue #11123)."""

from __future__ import annotations

import pytest

from klayout_tools.lef_blocks import lef_statements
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


@pytest.mark.parametrize(
    "before",
    [
        "",
        "TYPE CUT ;",
        "LAYER M1\n",
        "PORT END\n",
        # sky130 names a cut layer ``via``: a name, not the ``VIA`` keyword.
        "; LAYER via\n",
        "; END via\n",
    ],
)
def test_a_property_statement_is_removed_through_its_terminator(before):
    """Wherever a statement can start; its line breaks stay."""
    statements = lef_statements(f"{before} property a END\nb PORT c LAYER ; X ;")

    assert statements == f"{before} \n X ;"


@pytest.mark.parametrize("value", ["rev#2", "rev;2", "rev;", "rev;#2"])
def test_only_a_whole_token_terminates_property_data(value):
    text = (
        f'LAYER M#1\n  PROPERTY revision {value} end M#1 # ignore this ; and quote "\n'
        '    BEGINEXT "vendor" ; TYPE ROUTING ; END M#1\n'
        'BEGINEXT "vendor"\n  LAYER phantom TYPE CUT ; END phantom\n'
        "  PROPERTY unfinished vendor data\n  # vendor text ENDEXT\n"
        "LAYER M2 TYPE ROUTING ; END M2\n"
    )

    layers = parse_lef_header(text, sort_layers=False)["layers"]
    assert [(layer["name"], layer["type"]) for layer in layers] == [
        ("M#1", "ROUTING"),
        ("M2", "ROUTING"),
    ]


def test_a_property_value_does_not_count_as_a_port():
    text = (
        "MACRO m\n  PIN A\n    PROPERTY target PORT ;\n"
        "    PORT\n      LAYER M1 ;\n        RECT 0 0 1 1 ;\n    END\n"
        "  END A\nEND m\n"
    )

    ports = parse_lef_macro_pin_ports(text, require_complete=True)

    assert ports["m"]["A"] == [{"layer": "M1", "bbox_um": [0.0, 0.0, 1.0, 1.0]}]


def test_a_block_spelled_like_the_property_keyword_keeps_its_end():
    header = parse_lef_header(
        "LAYER property TYPE ROUTING ; END property\n"
        "MACRO property\n"
        "  PIN property\n"
        "    PORT\n      LAYER property ;\n        RECT 0 0 1 1 ;\n    END\n"
        "    PROPERTY note 1 ;\n"
        "    USE GROUND ;\n"
        "  END property\n"
        "END property\n"
        "MACRO next\n  CLASS CORE ;\nEND next\n"
    )

    assert [(layer["name"], layer["type"]) for layer in header["layers"]] == [
        ("property", "ROUTING")
    ]
    assert [macro["name"] for macro in header["macros"]] == ["next", "property"]
    assert header["macros"][1]["pins"] == [
        {"name": "property", "direction": None, "use": "GROUND", "has_port": True}
    ]


def test_keywords_ignore_case_while_identifiers_keep_their_spelling():
    header = parse_lef_header(
        "units database microns 2000 ; end units\n"
        "site CoreSite class core ; symmetry y ; size 0.5 by 3 ; end CoreSite\n"
        "layer TopMetal1 type routing ; direction horizontal ; width 1.6 ;\n"
        "end TopMetal1\n"
        "macro Sram\n"
        "  class block ;\n"
        "  site CoreSite ;\n"
        "  pin Vdd\n"
        "    direction inout ;\n"
        "    use power ;\n"
        "    port\n"
        "      layer Metal2 ;\n"
        "      rect 0 0 1 1 ;\n"
        "    end\n"
        "  end Vdd\n"
        "end Sram\n"
    )

    assert header["database_microns"] == 2000
    (site,), (layer,), (macro,) = header["sites"], header["layers"], header["macros"]
    assert (site["name"], site["class"], site["symmetry"], site["height_um"]) == (
        "CoreSite",
        "core",
        ["y"],
        3.0,
    )
    assert (layer["name"], layer["type"], layer["direction"], layer["width_um"]) == (
        "TopMetal1",
        "ROUTING",
        "HORIZONTAL",
        1.6,
    )
    assert (macro["name"], macro["class"], macro["site"]) == (
        "Sram",
        "block",
        "CoreSite",
    )
    assert macro["pins"] == [
        {"name": "Vdd", "direction": "INOUT", "use": "POWER", "has_port": True}
    ]
    # A closing name is an identifier, so it must match in case.
    assert parse_lef_header("LAYER M1 TYPE ROUTING ; END m1\n")["layers"] == []


def test_layer_references_are_not_read_as_layer_blocks():
    """`LAYER x ;` (vias, ports) and `PROPERTYDEFINITIONS` entries open no
    block, although the block matcher does not depend on line breaks."""
    header = parse_lef_header(
        "PROPERTYDEFINITIONS LAYER LEF58_TYPE STRING ; END PROPERTYDEFINITIONS\n"
        "VIA v1 LAYER M1 ; RECT 0 0 1 1 ; LAYER M2 ; RECT 0 0 1 1 ; END v1\n"
        "LAYER M1 TYPE ROUTING ; END M1 LAYER V1 TYPE CUT ; END V1\n"
        "LAYER M2 TYPE ROUTING ; END M2\n"
        "VIA v2 LAYER M1 ; RECT 0 0 1 1 ; END v2\n",
        sort_layers=False,
    )

    assert [(layer["name"], layer["type"]) for layer in header["layers"]] == [
        ("M1", "ROUTING"),
        ("V1", "CUT"),
        ("M2", "ROUTING"),
    ]


def test_scoped_layer_statements_add_no_layer_records():
    """A nondefault rule's `LAYER x ... END x` overrides widths; it must not
    replace the physical layer's record with a typeless second one."""
    header = parse_lef_header(
        "LAYER M3 TYPE ROUTING ; WIDTH 0.2 ; END M3\n"
        "nondefaultrule Wide\n"
        "  LAYER M3 WIDTH 1.0 ; SPACING 0.5 ; END M3\n"
        "  VIA wideVia LAYER M3 ; RECT 0 0 1 1 ; END wideVia\n"
        "  USEVIA Via1 ;\n"
        "end Wide\n"
        "VIARULE gen GENERATE LAYER M3 ; ENCLOSURE 0 0 ; END gen\n"
        "END LIBRARY\n"
    )

    assert [
        (layer["name"], layer["type"], layer["width_um"]) for layer in header["layers"]
    ] == [("M3", "ROUTING", 0.2)]
