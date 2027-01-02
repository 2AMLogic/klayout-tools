"""The macro supply-pin contact check on hand-written DEF (issue #11122)."""

from __future__ import annotations

from pathlib import Path

import pytest

from klayout_tools import place_and_route_macro_pg_contact as contact
from klayout_tools.lef_header import read_lef_header
from klayout_tools.place_and_route_macro_pg_contact import contact_report
from test_place_and_route_macro_pg_pins import _macros, macro_lef, one_line_vdd_lef

_TECH_LEF = (
    """VERSION 5.8 ;
UNITS
  DATABASE MICRONS 1000 ;
END UNITS
"""
    + "".join(
        f"""LAYER {name}
  TYPE ROUTING ;
  DIRECTION {direction} ;
  PITCH 0.42 ;
  WIDTH 0.16 ;
END {name}
LAYER Via{index}
  TYPE CUT ;
END Via{index}
"""
        for index, (name, direction) in enumerate(
            (("Metal1", "HORIZONTAL"), ("Metal2", "VERTICAL"), ("Metal3", "HORIZONTAL"))
        )
    )
    + "END LIBRARY\n"
)


def _def(
    special: dict[str, str] | None = None,
    *,
    orient: str = "N",
    regular: str = "",
    connections: dict[str, str] | None = None,
    component: str = "u_blk",
) -> str:
    """A DEF placing one ``pgblk`` at (40, 40) um with the given wiring."""
    special = special or {}
    connections = connections or {"VDD": "( * VDD )", "VSS": "( * VSS )"}
    nets = "".join(
        f"    - {net} {connections[net]} + USE POWER {special.get(net, '')} ;\n"
        for net in connections
    )
    regular_section = f"NETS 1 ;\n    {regular} ;\nEND NETS\n" if regular else ""
    return f"""VERSION 5.8 ;
DIVIDERCHAR "/" ;
BUSBITCHARS "[]" ;
DESIGN top ;
UNITS DISTANCE MICRONS 1000 ;
DIEAREA ( 0 0 ) ( 100000 100000 ) ;
VIAS 1 ;
    - v12 + RECT Metal1 ( -100 -100 ) ( 100 100 ) + RECT Via0 ( -50 -50 ) ( 50 50 )
      + RECT Metal2 ( -100 -100 ) ( 100 100 ) ;
END VIAS
COMPONENTS 2 ;
    - u0 some_std_cell + PLACED ( 1000 1000 ) N ;
    - {component} pgblk + FIXED ( 40000 40000 ) {orient} ;
END COMPONENTS
SPECIALNETS {len(connections)} ;
{nets}END SPECIALNETS
{regular_section}END DESIGN
"""


def _report(tmp_path: Path, text: str, macros: list[dict] | None = None) -> dict:
    path = tmp_path / "top.def"
    path.write_text(text, encoding="utf-8")
    tech = tmp_path / "tech.lef"
    tech.write_text(_TECH_LEF, encoding="utf-8")
    return contact_report(str(path), str(tech), macros or _macros(tmp_path))


def _untouched(tmp_path: Path, text: str) -> list[tuple[str, str | None]]:
    report = _report(tmp_path, text)
    assert (report["status"], report["reason"]) == ("measured", None)
    return [(entry["pin"], entry["net"]) for entry in report["untouched"]]


def _stripe(layer: str, start: tuple, end: tuple, width: int = 1000) -> str:
    return (
        f"+ ROUTED {layer} {width} + SHAPE STRIPE ( {start[0]} {start[1]} ) "
        f"( {end[0]} {end[1]} )"
    )


#: Wiring abutting the two pins of an unrotated placement: VDD spans
#: x 40..40.6, y 46..47 um and VSS x 59.4..60, y 42..43.
_VDD_TOUCHING = _stripe("Metal2", (30000, 46500), (40000, 46500))
_VSS_TOUCHING = _stripe("Metal2", (60000, 42500), (70000, 42500))


def test_wiring_abutting_both_pins_leaves_none_untouched(tmp_path):
    text = _def({"VDD": _VDD_TOUCHING, "VSS": _VSS_TOUCHING})

    assert _untouched(tmp_path, text) == []


@pytest.mark.parametrize(
    "vdd",
    [
        _stripe("Metal2", (30000, 46500), (39800, 46500)),  # short of the pin
        _stripe("Metal1", (30000, 46500), (45000, 46500)),  # wrong layer
        _stripe("Metal3", (30000, 46500), (45000, 46500)),
        _stripe("Metal2", (30000, 47500), (40000, 47500)),  # corner only
        "",
    ],
    ids=["short", "below", "above", "corner", "none"],
)
def test_a_pin_without_metal_of_its_net_is_untouched(tmp_path, vdd):
    text = _def({"VDD": vdd, "VSS": _VSS_TOUCHING})

    assert _untouched(tmp_path, text) == [("VDD", "VDD")]


def test_another_nets_wiring_over_the_pin_does_not_count(tmp_path):
    text = _def(
        {"VSS": _VDD_TOUCHING + " NEW Metal2 1000 ( 60000 42500 ) ( 70000 42500 )"}
    )

    assert _untouched(tmp_path, text) == [("VDD", "VDD")]


def test_a_via_pad_on_the_pin_layer_counts(tmp_path):
    via = "+ ROUTED Metal1 0 + SHAPE STRIPE ( 40300 46500 ) v12"
    text = _def({"VDD": via, "VSS": _VSS_TOUCHING})

    assert _untouched(tmp_path, text) == []


def test_a_rect_statement_counts(tmp_path):
    rect = "+ RECT Metal2 ( 39000 46000 ) ( 40000 47000 )"
    text = _def({"VDD": rect, "VSS": _VSS_TOUCHING})

    assert _untouched(tmp_path, text) == []


@pytest.mark.parametrize(
    "orient,vdd,vss",
    [
        # R90: VDD moves to the bottom edge (x 43..44), VSS to the top
        # (x 47..48, the footprint being 10 wide and 20 tall).
        ("W", ((43500, 30000), (43500, 40000)), ((47500, 60000), (47500, 70000))),
        # MY: the two pins swap sides.
        ("FN", ((60000, 46500), (70000, 46500)), ((30000, 42500), (40000, 42500))),
    ],
)
def test_a_rotated_or_flipped_macro_is_checked_where_its_pins_land(
    tmp_path, orient, vdd, vss
):
    placed = {
        "VDD": _stripe("Metal2", *vdd, width=800),
        "VSS": _stripe("Metal2", *vss, width=800),
    }
    unrotated = {"VDD": _VDD_TOUCHING, "VSS": _VSS_TOUCHING}

    assert _untouched(tmp_path, _def(placed, orient=orient)) == []
    assert [pin for pin, _ in _untouched(tmp_path, _def(unrotated, orient=orient))] == [
        "VDD",
        "VSS",
    ]


def test_signal_router_wiring_counts_for_a_pin_on_a_regular_net(tmp_path):
    text = _def(
        {"VSS": _VSS_TOUCHING},
        connections={"VSS": "( * VSS )"},
        regular="- aux ( u_blk VDD ) + ROUTED Metal2 ( 40300 46500 ) ( 40300 60000 )",
    )

    assert _untouched(tmp_path, text) == []


def test_a_pin_on_no_net_is_untouched_with_a_null_net(tmp_path):
    text = _def({"VSS": _VSS_TOUCHING}, connections={"VSS": "( * VSS )"})

    assert _untouched(tmp_path, text) == [("VDD", None)]


def test_an_explicit_connection_beats_the_wildcard(tmp_path):
    text = _def(
        {"VDD": _VDD_TOUCHING, "VSS": _VSS_TOUCHING},
        connections={"VDD": "( * VDD )", "VSS": "( * VSS ) ( u_blk VDD )"},
    )

    assert _untouched(tmp_path, text) == [("VDD", "VSS")]


def test_an_escaped_instance_name_is_matched_and_echoed(tmp_path):
    macros = _macros(tmp_path, {"instance": r"g\[0\]"})
    text = _def({"VSS": _VSS_TOUCHING}, component=r"g\[0\]")

    report = _report(tmp_path, text, macros)

    assert report["untouched"] == [{"instance": r"g\[0\]", "pin": "VDD", "net": "VDD"}]


@pytest.mark.parametrize(
    "text,reason",
    [
        (_def(component="u_else"), "places no component named u_blk"),
        (_def().replace("END SPECIALNETS", ""), "SPECIALNETS section has no END"),
        (_def().replace("COMPONENTS 2 ;", "COMPONENTS 3 ;"), "incomplete"),
        (_def().replace("UNITS DISTANCE MICRONS 1000 ;", ""), "no usable UNITS"),
        (_def().replace("MICRONS 1000 ;", "MICRONS 0 ;"), "no usable UNITS"),
        (_def().split("SPECIALNETS")[0], "no END DESIGN"),
        (
            _def({"VDD": _VDD_TOUCHING, "VSS": _VSS_TOUCHING}).replace(
                "END DESIGN", ""
            ),
            "no END DESIGN",
        ),
        (
            _def().replace("- u0 some_std_cell + PLACED ( 1000 1000 ) N ;", ";"),
            "COMPONENTS section has a malformed record",
        ),
    ],
    ids=[
        "component",
        "truncated",
        "miscounted",
        "units",
        "zero-units",
        "cut-after-components",
        "no-end-design",
        "empty-record",
    ],
)
def test_a_def_that_cannot_be_checked_is_unmeasured(tmp_path, text, reason):
    report = _report(tmp_path, text)

    assert report["status"] == "unmeasured"
    assert report["untouched"] is None
    assert reason in report["reason"]


def test_an_absent_lef_is_unmeasured(tmp_path):
    path = tmp_path / "top.def"
    path.write_text(_def(), encoding="utf-8")

    report = contact_report(str(path), str(tmp_path / "absent.lef"), _macros(tmp_path))

    assert (report["status"], report["untouched"]) == ("unmeasured", None)
    assert "absent.lef" in report["reason"]


def test_pin_geometry_the_reader_cannot_resolve_is_unmeasured(tmp_path):
    macros = _macros(tmp_path)
    Path(macros[0]["lef"]).write_text("VERSION 5.8 ;\nEND LIBRARY\n", "utf-8")

    report = _report(tmp_path, _def(), macros)

    assert (report["status"], report["untouched"]) == ("unmeasured", None)
    assert "u_blk" in report["reason"]


def test_no_def_is_unmeasured_not_an_empty_list(tmp_path):
    report = contact_report(None, "tech.lef", _macros(tmp_path))

    assert report == {
        "status": "unmeasured",
        "reason": "no DEF is written at this stage",
        "untouched": None,
    }


def test_macros_without_supply_pins_have_nothing_to_measure(tmp_path):
    macros = _macros(tmp_path, lef=macro_lef(supplies=False))

    assert contact_report(None, "tech.lef", macros)["untouched"] == []


def test_a_pin_declared_on_one_line_is_still_checked(tmp_path):
    macros = _macros(tmp_path, lef=one_line_vdd_lef())

    report = _report(tmp_path, _def({"VSS": _VSS_TOUCHING}), macros)

    assert report["untouched"] == [{"instance": "u_blk", "pin": "VDD", "net": "VDD"}]


@pytest.mark.parametrize(
    "foreign",
    ["FOREIGN pgblk 0 0 ;", "FOREIGN pgblk 2 3 ;"],
    ids=["zero-point", "non-zero-point"],
)
@pytest.mark.parametrize(
    "wiring,untouched",
    [
        ({"VSS": _VSS_TOUCHING}, [{"instance": "u_blk", "pin": "VDD", "net": "VDD"}]),
        ({"VDD": _VDD_TOUCHING, "VSS": _VSS_TOUCHING}, []),
    ],
    ids=["unreached", "reached"],
)
def test_a_foreign_statement_leaves_the_pins_at_the_def_placement(
    tmp_path, foreign, wiring, untouched
):
    text = _def(wiring)
    plain = _report(tmp_path, text, _macros(tmp_path))
    lef = macro_lef().replace("  ORIGIN 0 0 ;\n", f"  {foreign}\n  ORIGIN 0 0 ;\n")

    report = _report(tmp_path, text, _macros(tmp_path, lef=lef))

    assert (report["status"], report["reason"]) == ("measured", None)
    assert report["untouched"] == plain["untouched"] == untouched


def supply_overlaps(def_path: str, tech_lef: str, block_lef: str) -> list[str]:
    """Routing layers on which VDD and VSS wiring overlap or share an edge, in
    a DEF placing the macro as ``u_blk``."""
    routing = {
        layer["name"]
        for layer in read_lef_header(tech_lef)["layers"]
        if layer["type"] == "ROUTING"
    }
    design = contact._Def(Path(def_path).read_text(encoding="utf-8"), {"u_blk"})
    # A region reads from its layout, so both layouts must outlive the check.
    layouts = [
        contact._read(design.reduced(net), [tech_lef, block_lef], design.dbu_um)
        for net in ("VDD", "VSS")
    ]
    vdd, vss = (
        {
            name: region
            for name, region in contact._metal(layout).items()
            if name in routing and not region.is_empty()
        }
        for layout in layouts
    )
    assert vdd and vss, "no supply wiring to compare"
    return sorted(
        layer
        for layer in set(vdd) & set(vss)
        if contact._touches(vdd[layer], vss[layer])
    )


@pytest.mark.parametrize(
    "layer,y,shorted",
    [
        ("Metal2", 10000, ["Metal2"]),  # the same stripe
        ("Metal2", 10500, ["Metal2"]),  # overlapping
        ("Metal2", 11000, ["Metal2"]),  # a shared edge conducts
        ("Metal2", 11100, []),  # disjoint
        ("Metal3", 10000, []),  # another layer
    ],
    ids=["identical", "overlapping", "shared-edge", "disjoint", "other-layer"],
)
def test_the_live_no_shorts_helper_sees_a_short(tmp_path, layer, y, shorted):
    text = _def(
        {
            "VDD": _stripe("Metal2", (10000, 10000), (20000, 10000)),
            "VSS": _stripe(layer, (10000, y), (20000, y)),
        }
    )
    (tmp_path / "top.def").write_text(text, encoding="utf-8")
    (tmp_path / "tech.lef").write_text(_TECH_LEF, encoding="utf-8")
    (tmp_path / "blk.lef").write_text(macro_lef(), encoding="utf-8")

    found = supply_overlaps(
        *(str(tmp_path / name) for name in ("top.def", "tech.lef", "blk.lef"))
    )

    assert found == shorted
