"""Gate-level Verilog reference: a connectionless instance of a cell no
pin-order source declares (issue #8291). Split out of test_lvs.py for the
file-size ratchet."""

from __future__ import annotations

import json

import pytest

from klayout_tools.lvs import run_lvs
from klayout_tools.verilog_netlist import (
    VerilogNetlistError,
    convert_gate_level_verilog,
    convert_gate_level_verilog_expanded,
    parse_gate_level_verilog,
    parse_subckt_pin_orders,
)
from test_lvs import (
    _GATE_LEVEL_LAYOUT_SPICE_WITH_POWER,
    _GATE_LEVEL_LIBRARY_SPICE_WITH_POWER,
    _GATE_LEVEL_REFERENCE_VERILOG,
    _NETGEN_MATCH_LOG,
    _make_fake_pdk_library,
    _stub_netgen_subprocess,
    _write,
)

pytestmark = pytest.mark.usefixtures("real_build_identity_git")

#: `librelane-step-unit-tests` `netgen.lvs/002-success-flatten`'s own shape
#: (`spm.pnl.v`, line 5385): a module with no ports, instantiated with no
#: connections, that no pin-order source declares.
_CONNECTIONLESS_VERILOG = (
    "module top(a, y);\n  input a;\n  output y;\n"
    "  mylib__inv_1 u1 (.A(a), .Y(y));\n"
    "  test_cell test_instance();\n"
    "endmodule\n"
)


def _lookup_without(undeclared: str):
    """A pin-order lookup that resolves `mylib__inv_1` and nothing else."""
    return lambda cell: None if cell == undeclared else ["A", "Y"]


@pytest.mark.parametrize(
    "text, expected",
    [
        (".subckt test_cell\n.ends\n", {"test_cell": []}),
        (".subckt test_cell   \n.ends\n", {"test_cell": []}),
        (".SUBCKT test_cell\n.ENDS\n", {"test_cell": []}),
        (".subckt test_cell\n+\n.ends\n", {"test_cell": []}),
        (
            ".subckt a A B\n.ends\n.subckt test_cell\n.ends\n.subckt c C\n.ends\n",
            {"a": ["A", "B"], "test_cell": [], "c": ["C"]},
        ),
    ],
)
def test_parse_subckt_pin_orders_zero_pin_declaration(text, expected):
    """A `.subckt NAME` with no pin list is a declared zero-pin order, not a
    header to skip (issue #8291)."""
    assert parse_subckt_pin_orders(text) == expected


def test_parse_gate_level_verilog_records_connectionless_instances():
    """An empty `()` and a named-but-open `.A()` both leave `connections`
    empty; `connectionless` is what tells them apart."""
    text = (
        "module top(a);\n  input a;\n"
        "  cellx u0();\n  cellx u1(.A());\n  cellx u2(.A(a));\nendmodule\n"
    )
    instances = parse_gate_level_verilog(text)[0]["instances"]
    assert [inst["connectionless"] for inst in instances] == [True, False, False]
    assert [inst["connections"] for inst in instances] == [{}, {}, {"A": "a"}]


def test_convert_gate_level_verilog_connectionless_unknown_cell_writes_pinless_stub():
    """Issue #8291: `test_cell test_instance();` binds no pin, so it needs no
    pin order -- a pinless stub and a call with no nets keep the instance
    visible to the compare instead of aborting the conversion."""
    out = convert_gate_level_verilog(
        _CONNECTIONLESS_VERILOG, pin_order_lookup=_lookup_without("test_cell")
    )
    assert out == (
        ".SUBCKT top a y\n"
        "Xu1 a y mylib__inv_1\n"
        "Xtest_instance test_cell\n"
        ".ENDS top\n"
        ".SUBCKT mylib__inv_1 A Y\n"
        ".ENDS mylib__inv_1\n"
        ".SUBCKT test_cell\n"
        ".ENDS test_cell\n"
    )


def test_convert_gate_level_verilog_connectionless_with_declared_zero_pin_order():
    orders = parse_subckt_pin_orders(".subckt test_cell\n.ends\n")
    assert orders == {"test_cell": []}
    out = convert_gate_level_verilog(
        _CONNECTIONLESS_VERILOG,
        pin_order_lookup=lambda cell: {**orders, "mylib__inv_1": ["A", "Y"]}.get(cell),
    )
    assert "Xtest_instance test_cell" in out
    assert ".SUBCKT test_cell\n.ENDS test_cell" in out


@pytest.mark.parametrize(
    "instance",
    [
        "test_cell test_instance(.A());",
        "test_cell test_instance(.A(a));",
    ],
)
def test_convert_gate_level_verilog_unknown_cell_with_named_pin_still_errors(instance):
    """A named pin -- left open or wired -- is a connection a pinless stub
    cannot place, so the unresolvable-cell error stands."""
    text = _CONNECTIONLESS_VERILOG.replace("test_cell test_instance();", instance)
    with pytest.raises(VerilogNetlistError, match="no resolvable pin order"):
        convert_gate_level_verilog(text, pin_order_lookup=_lookup_without("test_cell"))


def test_convert_gate_level_verilog_declared_zero_pin_cell_with_connection_errors():
    """A declared zero-pin order is a real pin list: a connection to it is the
    existing unknown-pin error, never the connectionless fallback."""
    orders = parse_subckt_pin_orders(".subckt test_cell\n.ends\n")
    text = _CONNECTIONLESS_VERILOG.replace(
        "test_cell test_instance();", "test_cell test_instance(.A(a));"
    )
    with pytest.raises(VerilogNetlistError, match=r"resolved PDK pin list \[\]"):
        convert_gate_level_verilog(
            text,
            pin_order_lookup=lambda cell: {**orders, "mylib__inv_1": ["A", "Y"]}.get(
                cell
            ),
        )


@pytest.mark.parametrize(
    "instances",
    [
        "test_cell u0();\n  test_cell u1(.A(a));",
        "test_cell u1(.A(a));\n  test_cell u0();",
        "test_cell u0();\n  test_cell u1(.A());",
    ],
)
def test_convert_gate_level_verilog_unknown_cell_mixed_instances_error(instances):
    """The decision is per cell across every instance: a connectionless one
    must not let a connected one through as a pinless stub, in either
    order."""
    text = f"module top(a);\n  input a;\n  {instances}\nendmodule\n"
    with pytest.raises(VerilogNetlistError, match="no resolvable pin order"):
        convert_gate_level_verilog(text, pin_order_lookup=_lookup_without("test_cell"))


def test_convert_gate_level_verilog_connectionless_unknown_cell_in_submodule():
    """The per-cell decision spans modules: a connectionless instance in one
    module and a connected one in another still errors."""
    text = (
        "module leaf(a);\n  input a;\n  test_cell u0();\nendmodule\n"
        "module top(a);\n  input a;\n  leaf u1 (.a(a));\n"
        "  test_cell u2 (.A(a));\nendmodule\n"
    )
    with pytest.raises(VerilogNetlistError, match="no resolvable pin order"):
        convert_gate_level_verilog(text, pin_order_lookup=_lookup_without("test_cell"))


@pytest.mark.parametrize("top_first", [False, True])
def test_connectionless_leaf_declared_before_or_after_top(top_first):
    top = (
        "module top(a, y);\n"
        "  input a;\n"
        "  output y;\n"
        "  leaf uleaf (.sink(a), .drive(y));\n"
        "endmodule\n"
    )
    leaf = (
        "module leaf(drive, sink);\n"
        "  output drive;\n"
        "  input sink;\n"
        "  test_cell ghost();\n"
        "endmodule\n"
    )
    result = convert_gate_level_verilog(
        top + leaf if top_first else leaf + top,
        pin_order_lookup=lambda cell: None,
    )
    assert "Xuleaf y a leaf" in result.splitlines()
    assert "Xghost test_cell" in result.splitlines()
    assert ".SUBCKT leaf drive sink" in result.splitlines()


def test_convert_gate_level_verilog_expanded_connectionless_unknown_cell_needs_body():
    """The FinFET route shares the pin-order rule, so the pinless registration
    gets past it and stops at its own missing-body error -- naming an
    undeclared cell as such, with the explicit empty-body declaration that
    resolves it (issue #11570), never the declared-cell wording."""
    with pytest.raises(
        VerilogNetlistError,
        match=(
            r"'test_cell' is instantiated only with empty connection lists and "
            r"no pin-order source declares it.*'\.SUBCKT test_cell' / '\.ENDS "
            r"test_cell' block in a 'reference\.pin_order_files' entry"
        ),
    ) as excinfo:
        convert_gate_level_verilog_expanded(
            _CONNECTIONLESS_VERILOG,
            pin_order_lookup=_lookup_without("test_cell"),
            cell_body_lookup=lambda cell: (
                "M1 Y A VGND VGND nfet\n" if cell == "mylib__inv_1" else None
            ),
        )
    assert "has a pin order but" not in str(excinfo.value)


def test_convert_gate_level_verilog_expanded_declared_cell_without_body_keeps_wording():
    """A cell a source declares with pins but no body keeps the original
    error: nothing is undeclared, so the physical-only recipe does not apply."""
    verilog = _CONNECTIONLESS_VERILOG.replace("  test_cell test_instance();\n", "")
    with pytest.raises(
        VerilogNetlistError,
        match="'mylib__inv_1' has a pin order but no transistor-level",
    ):
        convert_gate_level_verilog_expanded(
            verilog,
            pin_order_lookup=_lookup_without("test_cell"),
            cell_body_lookup=lambda cell: None,
        )


# --- integration through run_lvs -------------------------------------------- #

_RUN_REFERENCE_VERILOG = _GATE_LEVEL_REFERENCE_VERILOG.replace(
    "endmodule", "  test_cell test_instance();\nendmodule"
)

#: The power-pin-carrying layout as `klt extract --abstract-cells` writes
#: it, plus the pinless cell's own black-box stub and its one pinless call.
_LAYOUT_WITH_PINLESS_CALL = (
    _GATE_LEVEL_LAYOUT_SPICE_WITH_POWER.replace(
        "X2 mid out VGND VPWR mylib__buf_1\n",
        "X2 mid out VGND VPWR mylib__buf_1\nXtest_instance test_cell\n",
    )
    + ".subckt test_cell\n.ends\n"
)


def _connectionless_request(tmp_path, layout_spice, library_spice):
    root = _make_fake_pdk_library(tmp_path, "myvariant", "mylib", library_spice)
    return {
        "layout": {
            "netlist": _write(tmp_path / "layout.spice", layout_spice),
            "top": "top",
        },
        "reference": {
            "netlist": _write(tmp_path / "ref.v", _RUN_REFERENCE_VERILOG),
            "top": "top",
            "form": "gate-level-verilog",
            "library": "mylib",
            "pdk": "myvariant",
            "pdk_root": root,
        },
    }


def test_run_lvs_gate_level_verilog_connectionless_unknown_cell_reaches_compare(
    tmp_path,
):
    """Issue #8291: a reference with `test_cell test_instance();` and no
    source declaring `test_cell` converts and reaches the compare instead of
    failing with "could not convert gate-level-verilog reference netlist".
    The power-pin derivation never sees the undeclared cell, so that check
    runs exactly as it does without the instance."""
    request = _connectionless_request(
        tmp_path,
        _LAYOUT_WITH_PINLESS_CALL,
        _GATE_LEVEL_LIBRARY_SPICE_WITH_POWER,
    )
    report = run_lvs(json.dumps(request))
    assert report["status"] == "match"
    assert report["error_count"] == 0
    assert report["category_counts"] == {"topology.top_level_pins_anchored": 1}
    assert report["power_connectivity"]["status"] == "match"


def test_run_lvs_gate_level_verilog_connectionless_declared_zero_pin_reaches_compare(
    tmp_path,
):
    """The explicit `.subckt test_cell` / `.ends` declaration the issue
    reporter tried is now read as a zero-pin order, so it too converts."""
    request = _connectionless_request(
        tmp_path,
        _LAYOUT_WITH_PINLESS_CALL,
        _GATE_LEVEL_LIBRARY_SPICE_WITH_POWER + ".subckt test_cell\n.ends\n",
    )
    report = run_lvs(json.dumps(request))
    assert report["status"] == "match"
    assert report["error_count"] == 0


def test_run_lvs_gate_level_verilog_connectionless_instance_is_compared_not_dropped(
    tmp_path,
):
    """The stub and call keep the instance visible: a layout without it is a
    real mismatch, not a clean compare against a reference that lost it."""
    request = _connectionless_request(
        tmp_path,
        _GATE_LEVEL_LAYOUT_SPICE_WITH_POWER,
        _GATE_LEVEL_LIBRARY_SPICE_WITH_POWER,
    )
    report = run_lvs(json.dumps(request))
    assert report["status"] == "mismatch"


def test_run_lvs_gate_level_verilog_connectionless_unknown_cell_netgen_engine(
    tmp_path, monkeypatch
):
    """The conversion runs before either engine, so the netgen engine gets
    past the instance too and reports a compare verdict."""
    _stub_netgen_subprocess(monkeypatch, log_text=_NETGEN_MATCH_LOG)
    request = _connectionless_request(
        tmp_path, _LAYOUT_WITH_PINLESS_CALL, _GATE_LEVEL_LIBRARY_SPICE_WITH_POWER
    )
    request["engine"] = "netgen"
    report = run_lvs(json.dumps(request))
    assert report["engine"] == "netgen"
    assert report["status"] == "match"
    assert report["error_count"] == 0
