"""Hierarchical name pairing for the pre-placement repair proof (#11118).

No EDA tools: the module under test only reads the mapped netlist's text.
"""

import pytest

from klayout_tools.synthesize_abc_stages import SynthesizeError
from klayout_tools.synthesize_preplacement_names import hierarchy_separator


def _separator(tmp_path, text, *, strict=False):
    path = tmp_path / "mapped.v"
    path.write_text(text)
    return hierarchy_separator(path, "top", strict=strict)


# `leaf` has a net `r0`, a bus `q` and a cell `g`.
_LEAF = """
module leaf(a, y);
  input a;
  wire a;
  output y;
  wire y;
  wire r0;
  wire [1:0] q;
  inv g (.A(a), .Y(r0));
endmodule
"""


def _design(body, *, ports="a, y", leaf=_LEAF):
    return f"{leaf}\nmodule top({ports});\n  input a;\n  output y;\n{body}\nendmodule\n"


def test_a_flat_netlist_needs_no_name_mapping(tmp_path):
    assert _separator(tmp_path, _design("  inv u (.A(a), .Y(y));", leaf="")) is None


def test_a_module_that_top_never_instantiates_is_ignored(tmp_path):
    assert _separator(tmp_path, _design("  inv u (.A(a), .Y(y));")) is None


@pytest.mark.parametrize("strict", [False, True])
def test_a_hierarchy_flattens_with_openroads_divider(tmp_path, strict):
    mid = "module mid(a, y);\n input a;\n output y;\n leaf u (.a(a), .y(y));\nendmodule"
    text = _design("  mid u_mid (.a(a), .y(y));", leaf=_LEAF + mid)
    assert _separator(tmp_path, text, strict=strict) == "/"


@pytest.mark.parametrize(
    "body",
    [
        pytest.param(r"  wire \u/other ;", id="a-slash-that-names-nothing-else"),
        pytest.param(r"  wire \u.r0 ;", id="a-dot"),
        pytest.param(r"  leaf \g[0].u (.a(a), .y(y));", id="a-generate-block"),
        pytest.param(r"  leaf \v/x (.a(a), .y(y));", id="an-instance-with-a-slash"),
        pytest.param("  wire r0;", id="the-same-net-name-in-two-scopes"),
    ],
)
def test_names_that_stay_distinct_are_kept(tmp_path, body):
    text = _design(f"{body}\n  leaf u (.a(a), .y(y));")
    assert _separator(tmp_path, text, strict=True) == "/"


@pytest.mark.parametrize(
    "body",
    [
        pytest.param(r"  wire \u/r0 ;", id="a-net"),
        pytest.param(r"  inv \u/g (.A(a), .Y(y));", id="an-instance"),
        pytest.param(r"  wire \u/g ;", id="a-net-named-like-an-instance"),
        pytest.param(r"  wire \u/a ;", id="a-port-of-the-instance"),
        pytest.param(r"  wire \u/q ;", id="a-bus"),
        pytest.param(r"  wire \u/q[1] ;", id="a-bus-bit"),
        pytest.param(r"  wire [3:0] \u/q ;", id="a-wider-bus"),
    ],
)
def test_a_name_that_collides_across_the_hierarchy_fails(tmp_path, body):
    text = _design(f"{body}\n  leaf u (.a(a), .y(y));")
    with pytest.raises(SynthesizeError, match=r"are both 'u/.*rename one of them"):
        _separator(tmp_path, text)


@pytest.mark.parametrize("strict", [False, True])
def test_punctuation_in_an_escaped_identifier_does_not_hide_a_clash(tmp_path, strict):
    text = (
        _LEAF
        + "module top(a, \\u=x/r0 , y);\n input a;\n input \\u=x/r0 ;\n"
        + " output y;\n leaf \\u=x (.a(a), .y(y));\nendmodule\n"
    )
    with pytest.raises(SynthesizeError, match="are both 'u=x/r0'"):
        _separator(tmp_path, text, strict=strict)


@pytest.mark.parametrize("tail", ["(*tag*)", "//tag", "/*tag*/", ";tag", "=tag"])
def test_punctuation_in_an_escaped_identifier_stays_in_the_name(tmp_path, tail):
    """``u/r0<tail>`` is not ``u/r0``, the net inside instance ``u``."""
    text = _design(f"  wire \\u/r0{tail} ;\n  leaf u (.a(a), .y(y));")
    assert _separator(tmp_path, text, strict=True) == "/"


def test_a_top_level_port_colliding_with_an_inner_net_fails(tmp_path):
    text = (
        _LEAF
        + "module top(a, \\u/r0 , y);\n input a;\n input \\u/r0 ;\n output y;\n"
        + " leaf u (.a(a), .y(y));\nendmodule\n"
    )
    with pytest.raises(SynthesizeError, match="are both 'u/r0'"):
        _separator(tmp_path, text)


def test_two_instance_paths_spelling_one_name_fail(tmp_path):
    """Neither instance is in ``top``'s own scope, and neither escapes ``top``."""
    modules = (
        "module c(a);\n input a;\nendmodule\n"
        "module first(a);\n input a;\n c \\b/c (.a(a));\nendmodule\n"
        "module second(a);\n input a;\n c c (.a(a));\nendmodule\n"
    )
    text = _design(r"  first a0 (.a(a));" + "\n" + r"  second \a0/b (.a(a));")
    with pytest.raises(SynthesizeError, match="are both 'a0/b/c'"):
        _separator(tmp_path, modules + text)


def test_a_clash_within_one_scope_fails_only_when_asked_to_be_strict(tmp_path):
    """A bus bit and an escaped scalar are distinct Verilog, but one STA name."""
    text = _design("  wire [1:0] n;\n  wire \\n[0] ;", leaf="")
    assert _separator(tmp_path, text) is None
    with pytest.raises(SynthesizeError, match=r"are both 'n\[0\]'"):
        _separator(tmp_path, text, strict=True)


def test_yosys_statement_forms_are_read(tmp_path):
    body = r"""
  (* src = "d.v:3" *)
  wire signed [3:0] w, x;
  wire \semi;colon ;
  assign w[3:0] = 4'h0;
  defparam u_ram .WIDTH = 8;
  ram #(
    .DEPTH(16),
    .INIT("a.hex")
  ) u_ram (
    .A(w[0]),
    .Y({ x[1], x[0] })
  );
  empty u_empty ();
  leaf u (.a(a), .y(y));
"""
    assert _separator(tmp_path, _design(body), strict=True) == "/"


@pytest.mark.parametrize(
    ("text", "message"),
    [
        pytest.param("endmodule\n", "module header", id="no-header"),
        pytest.param(
            "module top(a);\n always @* x = a;\nendmodule\n",
            "cannot read a statement",
            id="behavioural-code",
        ),
        pytest.param("module other(a);\nendmodule\n", "no module 'top'", id="no-top"),
    ],
)
def test_an_unreadable_netlist_fails(tmp_path, text, message):
    with pytest.raises(SynthesizeError, match=message):
        _separator(tmp_path, text)


def test_a_missing_netlist_fails(tmp_path):
    with pytest.raises(SynthesizeError, match="cannot read netlist"):
        hierarchy_separator(tmp_path / "absent.v", "top", strict=False)
