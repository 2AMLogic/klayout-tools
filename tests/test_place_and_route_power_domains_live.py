"""Live check (issue #12386): a macro with a core supply pair and an I/O one.

The oracle is OpenDB's terminal-to-net mapping, read back from the saved
floorplan database, not the response. It shows that rules naming a ``net``
put a ``sky130hd`` floorplan's ``IOVDD``/``IOVSS`` pins on their own
POWER/GROUND nets while ``VDD``/``VSS`` stay on the core pair; that an
instance-scoped rule leaves a second instance alone; and that such a rule
also takes a pin the library table would otherwise claim, since the engine
binds each pin by the first rule that matches it.

Gated by ``_LIVE_ONLY`` (``post-route-sta-live`` CI lane,
``-m live_openroad``) and measured on OpenROAD 26Q3-1510-g6cb3f2b704 with
sky130A. The stubbed-engine tier is
``tests/test_place_and_route_power_domains.py``.
"""

from __future__ import annotations

import json
import subprocess

import pytest

from klayout_tools.place_and_route import PlaceAndRouteError, run_place_and_route
from test_post_route_sta import _LIVE_ONLY

pytestmark = pytest.mark.usefixtures("real_build_identity_git")

_SUPPLIES = (
    ("VDD", "POWER", 1.0),
    ("IOVDD", "POWER", 6.0),
    ("IOVSS", "GROUND", 21.0),
    ("VSS", "GROUND", 27.0),
)


def _pin(name: str, use: str, x: float) -> str:
    return (
        f"  PIN {name}\n    DIRECTION INOUT ;\n    USE {use} ;\n    PORT\n"
        f"      LAYER met1 ;\n        RECT {x} 1.0 {x + 2.0} 29.0 ;\n"
        f"    END\n  END {name}\n"
    )


_MACRO_LEF = (
    "VERSION 5.7 ;\nMACRO io_block\n  CLASS BLOCK ;\n  ORIGIN 0.000 0.000 ;\n"
    "  FOREIGN io_block 0 0 ;\n  SIZE 30.000 BY 30.000 ;\n  SYMMETRY X Y R90 ;\n"
    + "".join(_pin(*supply) for supply in _SUPPLIES)
    + "  PIN A\n    DIRECTION INPUT ;\n    USE SIGNAL ;\n    PORT\n"
    "      LAYER li1 ;\n        RECT 14.5 0.0 15.5 0.5 ;\n    END\n  END A\n"
    "END io_block\nEND LIBRARY\n"
)

_NETLIST = """\
module top (input wire a, output wire y);
  io_block u0 (.A(a));
  io_block u1 (.A(a));
  sky130_fd_sc_hd__inv_1 i0 (.A(a), .Y(y));
endmodule
"""


def _io_rules(**scope) -> list[dict[str, str]]:
    return [
        {"net_role": "power", "net": "IOVDD", "pin_pattern": "^IOVDD$", **scope},
        {"net_role": "ground", "net": "IOVSS", "pin_pattern": "^IOVSS$", **scope},
    ]


def _run(directory, rules, *, gate: bool = False) -> dict:
    """Two I/O macros and one inverter on the sky130hd preset, floorplan only."""
    directory.mkdir(exist_ok=True)
    (directory / "blk.lef").write_text(_MACRO_LEF, encoding="utf-8")
    (directory / "top.v").write_text(_NETLIST, encoding="utf-8")
    request = {
        "engine": "openroad",
        "netlist": "top.v",
        "hdl_toplevel": "top",
        "pdk": {"cell_library": "sky130_fd_sc_hd", "corner": "tt_025C_1v80"},
        "floorplan": {
            "method": "explicit",
            "die_area_um": [0, 0, 300, 300],
            "core_area_um": [10, 10, 290, 290],
            "site": "unithd",
        },
        "macros": [
            {"instance": name, "lef": "blk.lef", "x_um": x, "y_um": 100}
            | {"orientation": "R0"}
            for name, x in (("u0", 60), ("u1", 180))
        ],
        "power": {
            "preset": "sky130hd",
            "global_connections": rules,
            "require_connected_supplies": gate,
        },
        "seed": 1,
        "target_stage": "floorplan",
    }
    (directory / "request.json").write_text(json.dumps(request), encoding="utf-8")
    return run_place_and_route(str(directory / "request.json"), pdk_variant="sky130A")


def _terminals(directory) -> dict[str, tuple[str, str, bool] | None]:
    """``{<macro>/<supply pin>: (net, net sigtype, special) | None}`` from the
    saved floorplan database."""
    (database,) = directory.rglob("top_floorplan.odb")
    names = " ".join(name for name, _use, _x in _SUPPLIES)
    (directory / "read.tcl").write_text(
        f"read_db {{{database}}}\n"
        "foreach inst {u0 u1} {\n"
        f"  foreach pin {{{names}}} {{\n"
        "    set net [[[[ord::get_db_block] findInst $inst] findITerm $pin] getNet]\n"
        '    if {$net eq "NULL"} { puts "TERM $inst/$pin"; continue }\n'
        '    puts "TERM $inst/$pin [$net getName] [$net getSigType] '
        '[$net isSpecial]"\n'
        "  }\n"
        "}\n",
        encoding="utf-8",
    )
    result = subprocess.run(
        ["openroad", "-no_init", "-exit", "read.tcl"],
        cwd=directory,
        text=True,
        capture_output=True,
        check=True,
        timeout=300,
    )
    rows = [
        line.split()[1:]
        for line in result.stdout.splitlines()
        if line.startswith("TERM ")
    ]
    return {
        term: (net[0], net[1], net[2] == "1") if net else None for term, *net in rows
    }


_CORE_VDD = ("VDD", "POWER", True)
_CORE_VSS = ("VSS", "GROUND", True)
_IO_VDD = ("IOVDD", "POWER", True)
_IO_VSS = ("IOVSS", "GROUND", True)


@_LIVE_ONLY
def test_live_both_pairs_land_on_their_own_nets_and_pass_the_gate(
    tmp_path, monkeypatch
):
    monkeypatch.setenv("PDK", "sky130A")

    report = _run(tmp_path, _io_rules(), gate=True)

    assert report["status"] == "ok"
    assert [r.get("net") for r in report["power"]["global_connections"]] == [
        "IOVDD",
        "IOVSS",
    ]
    for field in ("unconnected_supplies", "crossed_supplies"):
        assert report["power"][field] == {"count": 0, "sample": [], "reason": None}
    assert _terminals(tmp_path) == {
        f"{inst}/{pin}": net
        for inst in ("u0", "u1")
        for pin, net in (
            ("VDD", _CORE_VDD),
            ("IOVDD", _IO_VDD),
            ("IOVSS", _IO_VSS),
            ("VSS", _CORE_VSS),
        )
    }


@_LIVE_ONLY
def test_live_instance_scoped_rules_leave_the_twin_instance_open(tmp_path, monkeypatch):
    """``u1`` has the same pin names and no matching rule: its I/O pins stay
    without a net, are named, and fail the strict gate."""
    monkeypatch.setenv("PDK", "sky130A")
    rules = _io_rules(inst_pattern="^u0$")
    open_pins = ["u1/IOVDD", "u1/IOVSS"]

    report = _run(tmp_path / "open", rules)

    block = report["power"]["unconnected_supplies"]
    assert block["count"] == 2
    assert sorted(block["sample"]) == open_pins
    assert report["power"]["crossed_supplies"]["count"] == 0
    (warning,) = [w for w in report["warnings"] if "unconnected supply pins" in w]
    assert all(pin in warning for pin in open_pins)
    terminals = _terminals(tmp_path / "open")
    assert terminals["u0/IOVDD"] == _IO_VDD
    assert terminals["u0/IOVSS"] == _IO_VSS
    assert terminals["u1/IOVDD"] is None
    assert terminals["u1/IOVSS"] is None
    assert terminals["u1/VDD"] == _CORE_VDD

    with pytest.raises(PlaceAndRouteError) as exc:
        _run(tmp_path / "gated", rules, gate=True)

    assert str(exc.value).startswith("request.power.require_connected_supplies")
    assert all(pin in str(exc.value) for pin in open_pins)


@_LIVE_ONLY
def test_live_a_named_net_rule_takes_a_pin_from_the_library_table(
    tmp_path, monkeypatch
):
    """``^VDD$`` is the table's own pattern: the instance's ``VDD`` moves to
    the named net all the same, and only that instance's."""
    monkeypatch.setenv("PDK", "sky130A")
    rules = [
        *_io_rules(),
        {
            "net_role": "power",
            "net": "IOVDD",
            "pin_pattern": "^VDD$",
            "inst_pattern": "^u1$",
        },
    ]

    report = _run(tmp_path, rules, gate=True)

    terminals = _terminals(tmp_path)
    assert terminals["u1/VDD"] == _IO_VDD
    assert terminals["u0/VDD"] == _CORE_VDD
    assert report["power"]["library_rail_labels"] == {"VPWR": "VDD", "VGND": "VSS"}


@_LIVE_ONLY
def test_live_pins_on_an_opposite_role_secondary_net_are_crossed(tmp_path, monkeypatch):
    """The two I/O patterns swapped: nothing is open, and only knowing the
    role each secondary net was declared with finds the cross."""
    monkeypatch.setenv("PDK", "sky130A")
    rules = [
        {"net_role": "ground", "net": "IOVSS", "pin_pattern": "^IOVDD$"},
        {"net_role": "power", "net": "IOVDD", "pin_pattern": "^IOVSS$"},
    ]
    crossed = ["u0/IOVDD", "u0/IOVSS", "u1/IOVDD", "u1/IOVSS"]

    report = _run(tmp_path / "open", rules)

    assert report["status"] == "ok"
    assert report["power"]["unconnected_supplies"]["count"] == 0
    block = report["power"]["crossed_supplies"]
    assert block["count"] == 4
    assert sorted(block["sample"]) == crossed
    (warning,) = [w for w in report["warnings"] if w.startswith("crossed supply")]
    assert all(pin in warning for pin in crossed)

    with pytest.raises(PlaceAndRouteError) as exc:
        _run(tmp_path / "gated", rules, gate=True)

    assert "4 instance supply pins sit on the opposite rail" in str(exc.value)
    assert all(pin in str(exc.value) for pin in crossed)
