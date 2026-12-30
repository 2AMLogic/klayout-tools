"""The netlist rewrite behind issue #11854: instance ``#(...)`` parameter
overrides, which OpenSTA's Verilog reader rejects, are removed from a derived
copy. ``tests/test_openroad_verilog_verbs.py`` covers the commands using it.
"""

from __future__ import annotations

import pytest

from klayout_tools.openroad_verilog import engine_netlist, strip_parameter_overrides
from klayout_tools.post_route_sta import PostRouteStaError
from openroad_verilog_fixtures import NETLIST, REMOVED, sha256

# -- the text rewrite -------------------------------------------------------- #


def test_only_the_override_blocks_change():
    text, removed = strip_parameter_overrides(NETLIST)

    assert removed == REMOVED
    expected = NETLIST.replace(
        """#(
    .P(32'sd4),
    .S("a)#(\\"b")
  )""",
        " \n\n\n",
    ).replace(
        """#(
    .P(-32'sd9)
  )""",
        " \n\n",
    )
    assert text == expected
    # Line numbers in an engine diagnostic still match the supplied netlist.
    assert text.count("\n") == NETLIST.count("\n")
    assert strip_parameter_overrides(text) == (text, [])


@pytest.mark.parametrize(
    "statement, instances, parameters",
    [
        pytest.param(
            "ram#(.P(1))u0(.a(a));",
            ["u0"],
            [("P", "1")],
            id="no-whitespace",
        ),
        pytest.param(
            'ram #(4, "x)") u0 (.a(a));',
            ["u0"],
            [(None, "4"), (None, '"x)"')],
            id="positional",
        ),
        pytest.param(
            "ram #(.A({4'h1, 4'h2}), .B($clog2(8)), .E()) u0 (.a(a));",
            ["u0"],
            [("A", "{4'h1, 4'h2}"), ("B", "$clog2(8)"), ("E", "")],
            id="nested-brackets",
        ),
        pytest.param(
            "\\my.ram  #(.\\P$ (2)) \\u#0  (.a(a));",
            ["u#0"],
            [("P$", "2")],
            id="escaped-names",
        ),
        pytest.param(
            "ram #(.P(2)) u0 [1:0] (.a(a)), u1 (.a(b));",
            ["u0", "u1"],
            [("P", "2")],
            id="array-and-list",
        ),
    ],
)
def test_override_forms(statement, instances, parameters):
    netlist = f"module top(input a, input b);\n  {statement}\nendmodule\n"

    text, removed = strip_parameter_overrides(netlist)

    assert [entry["instance"] for entry in removed] == instances
    for entry in removed:
        assert [(p["name"], p["value"]) for p in entry["parameters"]] == parameters
    assert "#(" not in text.replace("\\u#0", "")
    # Instance connections and names are untouched.
    assert text[text.index(instances[0]) :] == netlist[netlist.index(instances[0]) :]


@pytest.mark.parametrize(
    "netlist",
    [
        pytest.param(
            "module top(input a);\n  buf_1 u0 (.a(a));\nendmodule\n", id="plain"
        ),
        pytest.param("// ram #(.P(1)) u0 (\nmodule top; endmodule\n", id="line"),
        pytest.param("/* ram #(.P(1)) u0 ( */\nmodule top; endmodule\n", id="block"),
        pytest.param(
            'module top;\n  initial $display("ram #(.P(1)) u0 (");\nendmodule\n',
            id="string",
        ),
        pytest.param(
            '(* note = "a*) ram #(.P(1)) u0 (" *)\nmodule top; endmodule\n',
            id="attribute",
        ),
        pytest.param(
            "module top;\n  wire \\ram#(1)x ;\nendmodule\n", id="escaped-identifier"
        ),
        pytest.param(
            "module top(input a, output y);\n  and #(1) g0 (y, a, a);\nendmodule\n",
            id="gate-delay",
        ),
        pytest.param(
            "module top #(parameter W = 1) (input a);\nendmodule\n", id="module-header"
        ),
        pytest.param(
            "module top;\n  initial begin #(5) check(q); end\nendmodule\n",
            id="statement-delay",
        ),
        pytest.param(
            "module top;\n  ram #(.P(1) u0 (.a(a));\nendmodule\n", id="unbalanced"
        ),
    ],
)
def test_other_text_is_not_rewritten(netlist):
    assert strip_parameter_overrides(netlist) == (netlist, [])


def test_module_is_named_per_hierarchy_level():
    netlist = (
        "module leaf(input a);\n  ram #(.P(1)) u0 (.a(a));\nendmodule\n"
        "module top(input a);\n  ram #(.P(2)) u0 (.a(a));\nendmodule\n"
    )

    _, removed = strip_parameter_overrides(netlist)

    assert [(e["module"], e["instance"]) for e in removed] == [
        ("leaf", "u0"),
        ("top", "u0"),
    ]


# -- the derived file -------------------------------------------------------- #


def test_netlist_without_overrides_is_read_as_supplied(tmp_path):
    netlist = tmp_path / "top.v"
    netlist.write_text("module top; // ram #(.P(1)) u0 (\nendmodule\n")

    result = engine_netlist(str(netlist), str(tmp_path / "work"), error_cls=ValueError)

    assert (result.path, result.removed) == (str(netlist), [])
    assert result.report_fields(lambda path: {"path": path}) == {}
    assert not (tmp_path / "work").exists()


def test_derived_copy_keeps_every_other_byte(tmp_path):
    netlist = tmp_path / "top.v"
    supplied = b"// \xff\r\nmodule top;\r\n  ram #(.P(1)) u0 ();\r\nendmodule\r\n"
    netlist.write_bytes(supplied)

    result = engine_netlist(str(netlist), str(tmp_path / "work"), error_cls=ValueError)

    assert result.path == str(tmp_path / "work" / "top.engine.v")
    derived = tmp_path / "work" / "top.engine.v"
    assert derived.read_bytes() == supplied.replace(b"#(.P(1))", b" ")
    assert netlist.read_bytes() == supplied
    record = result.report_fields(lambda path: {"scope": "test"})["engine_netlist"]
    assert record["content_hash"] == sha256(derived)
    assert record["scope"] == "test"


def test_unreadable_netlist_raises_the_callers_error(tmp_path):
    with pytest.raises(PostRouteStaError, match="could not prepare the netlist"):
        engine_netlist(
            str(tmp_path / "missing.v"), str(tmp_path), error_cls=PostRouteStaError
        )
