"""Issue #8577: the gate-level Verilog parser split out of `verilog_netlist`
into three `shared-core` leaves keeps the facade's import contract intact.

`klayout_tools.verilog_netlist` stays the one module every sibling and test
imports from, so each name must still resolve there -- and must be the leaf
module's own object, never a second definition. Two copies of
`VerilogNetlistError` would be the quiet failure: `except VerilogNetlistError`
in one module would let the other module's error sail past.
"""

import re
import subprocess
import sys

import pytest

from klayout_tools import _verilog_netlist_expr as expr
from klayout_tools import _verilog_netlist_parse as parse
from klayout_tools import verilog_netlist

#: Every name a sibling module or test imports from the facade.
FACADE_NAMES = (
    "VerilogNetlistError",
    "ParsedVerilogInstance",
    "ParsedVerilogModule",
    "apply_module_names",
    "parse_gate_level_verilog",
    "collect_gate_level_port_aliases",
    "convert_gate_level_verilog",
    "convert_gate_level_verilog_expanded",
    "parse_subckt_pin_orders",
    "parse_subckt_blocks",
    "_parse_with_names",
    "_parse_module_chunk",
    "_parse_header",
    "_CONST_NET_NAMES",
)

_PIN_ORDERS = {"buf_cell": ["A", "Z"]}
_BODY = {name: f".SUBCKT {name} body\n.ENDS {name}\n" for name in _PIN_ORDERS}
_FLAT = """\
module top(a, y);
  input a;
  output y;
  buf_cell u0 (.A(a), .Z(y));
endmodule
"""
PARSED_MODULE_KEYS = ("name", "ports", "instances", "port_aliases")
PARSED_INSTANCE_KEYS = ("cell", "name", "connectionless", "connections")


@pytest.mark.parametrize("name", FACADE_NAMES)
def test_facade_still_resolves_every_imported_name(name):
    assert hasattr(verilog_netlist, name)


@pytest.mark.parametrize(
    "name",
    ["VerilogNetlistError", "ParsedVerilogInstance", "ParsedVerilogModule"],
)
def test_facade_reexports_the_leaf_definitions(name):
    assert getattr(verilog_netlist, name) is getattr(expr, name)


@pytest.mark.parametrize(
    ("facade_name", "leaf_name"),
    [
        ("parse_gate_level_verilog", "parse_gate_level_verilog"),
        ("collect_gate_level_port_aliases", "collect_gate_level_port_aliases"),
        ("_parse_with_names", "_parse_with_names"),
        ("_parse_module_chunk", "_parse_module_chunk"),
        ("_parse_header", "_parse_header"),
    ],
)
def test_facade_reexports_the_leaf_parsers(facade_name, leaf_name):
    assert getattr(verilog_netlist, facade_name) is getattr(parse, leaf_name)


def test_typed_dicts_match_the_parsed_dict_shapes():
    module = verilog_netlist.parse_gate_level_verilog(_FLAT)[0]
    assert set(module) == set(PARSED_MODULE_KEYS)
    assert set(module["instances"][0]) == set(PARSED_INSTANCE_KEYS)
    assert isinstance(module, dict)
    assert isinstance(module["instances"][0], dict)


#: The parser family's import DAG (issue #8577): each module, fresh in its
#: own interpreter, may load only itself plus the family modules listed --
#: a cycle or a leaf reaching past its declared dependencies shows up as an
#: extra name here.
_FAMILY_IMPORTS = {
    "_verilog_netlist_expr": set(),
    "_verilog_netlist_assign": {"_verilog_netlist_expr"},
    "_verilog_netlist_parse": {
        "_verilog_netlist_assign",
        "_verilog_netlist_expr",
        "verilog_module_names",
    },
    "verilog_module_names": {"_verilog_netlist_expr"},
    "verilog_pin_bind": {"_verilog_netlist_expr"},
}
_FAMILY = (*_FAMILY_IMPORTS, "verilog_netlist")

_PROBE = """
import sys
import importlib
importlib.import_module("klayout_tools." + sys.argv[1])
print(" ".join(sorted(m.rsplit(".", 1)[-1] for m in sys.modules
                      if m.rsplit(".", 1)[-1] in set(sys.argv[2:]))))
"""


@pytest.mark.parametrize("module", _FAMILY_IMPORTS)
def test_parser_family_imports_are_acyclic(module):
    """`verilog_pin_bind` once late-imported the whole facade for its error
    class; each leaf must now load only its declared dependencies."""
    proc = subprocess.run(
        [sys.executable, "-I", "-c", _PROBE, module, *_FAMILY],
        capture_output=True,
        text=True,
        timeout=120,
    )
    assert proc.returncode == 0, proc.stderr[-400:]
    loaded = set(proc.stdout.split())
    assert loaded == {module, *_FAMILY_IMPORTS[module]}


def test_pin_bind_errors_are_caught_through_the_facade_class():
    """`verilog_pin_bind` raises the leaf's error class; a caller catching
    `klayout_tools.verilog_netlist.VerilogNetlistError` must still see it."""
    unknown_pin = _FLAT.replace(".Z(y)", ".NOPE(y)")
    with pytest.raises(verilog_netlist.VerilogNetlistError, match="NOPE"):
        verilog_netlist.convert_gate_level_verilog(
            unknown_pin, pin_order_lookup=_PIN_ORDERS.get
        )
    with pytest.raises(verilog_netlist.VerilogNetlistError, match="NOPE"):
        verilog_netlist.convert_gate_level_verilog_expanded(
            unknown_pin,
            pin_order_lookup=_PIN_ORDERS.get,
            cell_body_lookup=_BODY.get,
        )


#: Malformed `module` headers `_parse_header` (test-imported from the facade)
#: refuses by name -- the wording is the strict parser's contract ("raises
#: VerilogNetlistError naming the offending construct"), so the move has to
#: keep both the raise and its message.
_HEADER_REJECTIONS = (
    ("foo", "expected a 'module' declaration to open this block"),
    ("module top", "'module' declaration has no port list"),
    ("module 123 (a)", "'module' declaration has no valid name"),
    ("module top (a", "port list is not closed"),
    ("module top (a) extra", "has unexpected trailing content"),
)


@pytest.mark.parametrize(("statement", "message"), _HEADER_REJECTIONS)
def test_header_rejections_keep_their_messages(statement, message):
    with pytest.raises(verilog_netlist.VerilogNetlistError, match=re.escape(message)):
        verilog_netlist._parse_header(statement)


#: Malformed bodies the strict public parser refuses by name -- one per
#: error exit of the moved `_parse_instance_statement` / `_parse_module_chunk`.
_BODY_REJECTIONS = (
    ("foo;", "expected an instance declaration"),
    ("buf_cell u0 extra (.A(a));", "before the connection list"),
    ("buf_cell u0 (.A(a;", "connection list is not closed"),
    ("buf_cell u0 (.A(a)) extra;", "has unexpected trailing content"),
    ("buf_cell u0 (a);", "has a positional (non-named) connection"),
    ("input;", "names no signal"),
)


@pytest.mark.parametrize(("body", "message"), _BODY_REJECTIONS)
def test_body_rejections_keep_their_messages(body, message):
    with pytest.raises(verilog_netlist.VerilogNetlistError, match=re.escape(message)):
        verilog_netlist.parse_gate_level_verilog(
            f"module top(a);\n  {body}\nendmodule\n"
        )


def test_empty_module_chunk_is_rejected_and_a_blank_statement_is_not():
    """`_parse_module_chunk` (test-imported from the facade) names an empty
    body, while an empty statement inside a module (`;;`) is simply skipped."""
    with pytest.raises(verilog_netlist.VerilogNetlistError, match="empty module body"):
        verilog_netlist._parse_module_chunk("")
    modules = verilog_netlist.parse_gate_level_verilog(
        "module top(a);\n  input a;\n;\n  buf_cell u0 (.A(a), .Z(y));\nendmodule\n"
    )
    assert [(inst["name"], inst["cell"]) for inst in modules[0]["instances"]] == [
        ("u0", "buf_cell")
    ]
