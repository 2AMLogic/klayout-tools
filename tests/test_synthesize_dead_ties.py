"""Dead tie cells (issue #9242): `hilomap` turns *every* constant driver
into a tie cell without looking for a load, so the `x` bits `setundef -zero`
materialises on front-end leftovers (an inlined `function`'s argument, local
and result wires) each became a tie cell driving a net nothing reads. The
generated script therefore runs one `clean` after `hilomap`, so a tie cell
that drives no load is removed before `stat` and `write_verilog`, while one
that has a load is kept -- the ordering `setundef -zero` -> `hilomap` from
issues #1973/#5074 is untouched."""

import re
import shutil

import pytest

from klayout_tools.synthesize import run_synthesize
from test_synthesize import (
    _GCD_RTL,
    _REAL_SKY130_VARIANT,
    _TIE_CONST_RTL,
    _X_CONSTANT_RE,
    _abs_path,
    _base_request,
    _isolate_pdk,
    _make_pdk_install,
    _script_lines,
    _setup_success_env,
    _stub_yosys_success,
    _write,
    _write_request,
)

pytestmark = pytest.mark.usefixtures("real_build_identity_git")

_TIE_CELL = "sky130_fd_sc_hd__conb_1"
_HILOMAP_LINE = f"hilomap -hicell {_TIE_CELL} HI -locell {_TIE_CELL} LO"

#: The issue's own repro: a `function` called twice. Yosys inlines each call
#: and leaves the call's argument, local and result wires behind, undriven
#: (`connect ... 32'x`) and public-named, so the pre-`setundef` `clean`
#: keeps them; `setundef -zero` gives each a constant driver and `hilomap`
#: one tie cell per bit. Measured on Yosys 0.67 (Linux/gcc) + sky130 HD
#: `tt_025C_1v80`: 518 instances before this fix, 201 of them `conb_1`
#: driving no load; 317 after, with the 64 flops unchanged.
_DEAD_TIE_RTL = """\
module tie_fn (
    input  logic        clk_i,
    input  logic [3:0]  be_i,
    input  logic [31:0] wdata_i,
    output logic [31:0] q_lo_o,
    output logic [31:0] q_hi_o
);
  logic [63:0] base_q;

  function automatic logic [31:0] merge(input logic [31:0] base, input logic [3:0] be);
    logic [31:0] r;
    r = base;
    for (int b = 0; b < 4; b++) if (be[b]) r[8*b +: 8] = wdata_i[8*b +: 8];
    return r;
  endfunction

  always_comb begin
    q_lo_o = merge(base_q[31:0], be_i);
    q_hi_o = merge(base_q[63:32], be_i);
  end

  always_ff @(posedge clk_i) base_q <= {q_hi_o, q_lo_o} + 64'd1;
endmodule
"""

_PRE_FIX_INSTANCE_COUNT = 518
_FLOP_COUNT = 64

#: The live-tie control reuses `test_synthesize._TIE_CONST_RTL`, which needs
#: exactly two constant ties and gives each a different kind of load:
#: `q[0]`'s resettable flop has a constant-1 `D` pin (an internal net), and
#: `q[5]` is a constant-0 output port bit. Measured on Yosys 0.67 + sky130 HD
#: `tt_025C_1v80`: `conb_1 .HI(<net>)` feeds that flop's `.D(<net>)` and
#: `conb_1 .LO(q[5])` drives the port, both before and after this fix (two
#: `conb_1`, five `dfrtp_1`). It is a control for "a tie cell that has a load
#: is kept", so each tie is checked against where it connects, not just
#: counted.
_LIVE_TIE_COUNT = 2
_LIVE_FLOP_COUNT = 5

#: One mapped sky130 instance in `write_verilog -noattr` text:
#: `<cell> <name> ( .PIN(net), ... );`. The `module` header never matches
#: because its name is not a `sky130_fd_sc_hd__*` cell.
_INSTANCE_RE = re.compile(r"(sky130_fd_sc_hd__\w+)\s+\S+\s*\((.*?)\);", re.DOTALL)
_PIN_RE = re.compile(r"\.(\w+)\(([^)]*)\)")


@pytest.fixture
def tmp_path(tmp_path):
    """Seed the `.git` marker issue #1844's `{path, scope}` shape keys on,
    so `_abs_path` resolves the run's artifacts (mirrors `test_synthesize`)."""
    (tmp_path / ".git").mkdir()
    return tmp_path


requires_engine = pytest.mark.skipif(
    shutil.which("yosys") is None or _REAL_SKY130_VARIANT is None,
    reason="needs yosys and a real sky130_fd_sc_hd liberty",
)


def _tie_tail(script_path):
    """The script's lines from the `clean` before `setundef` through the
    `stat` line, so a test asserts the tie-cell tail as one sequence."""
    lines = _script_lines(script_path)
    start = lines.index("setundef -zero") - 1
    stat = next(i for i, line in enumerate(lines) if " stat -liberty " in line)
    return lines[start : stat + 1]


def _run(tmp_path, monkeypatch, source, hdl_toplevel, **request_overrides):
    root, variant = _REAL_SKY130_VARIANT
    monkeypatch.setenv("PDK_ROOT", root)
    monkeypatch.setenv("PDK", variant)
    request = _base_request(
        sources=[source], hdl_toplevel=hdl_toplevel, **request_overrides
    )
    return run_synthesize(_write_request(tmp_path / "request.json", request))


def _netlist(report, tmp_path):
    with open(_abs_path(report["netlist_path"], tmp_path), encoding="utf-8") as handle:
        return handle.read()


def _instances(netlist):
    """`[(cell, {pin: net})]` for every mapped instance in the netlist text,
    so a test compares a driver's net with its sink's without depending on
    the wire name Yosys generated for it."""
    return [
        (cell, {pin: net.strip() for pin, net in _PIN_RE.findall(body)})
        for cell, body in _INSTANCE_RE.findall(netlist)
    ]


@requires_engine
@pytest.mark.skipif(shutil.which("sv2v") is None, reason="needs sv2v")
def test_dead_tie_cells_are_removed_after_hilomap(tmp_path, monkeypatch):
    """Issue #9242: the inlined `function`'s leftover wires become `x`, then
    constant drivers, then tie cells -- every one driving a net with no
    load. One `clean` after `hilomap` removes them before `stat` counts
    them, and removes nothing else: the 64 flops survive."""
    _write(tmp_path / "tie_fn.sv", _DEAD_TIE_RTL)
    report = _run(tmp_path, monkeypatch, "tie_fn.sv", "tie_fn", sv_frontend="sv2v")

    assert report["status"] == "ok"
    assert report["instance_counts_by_type"].get(_TIE_CELL, 0) == 0
    assert report["instance_count"] < _PRE_FIX_INSTANCE_COUNT
    flops = sum(
        count
        for cell, count in report["instance_counts_by_type"].items()
        if cell.startswith("sky130_fd_sc_hd__df")
    )
    assert flops == _FLOP_COUNT

    netlist = _netlist(report, tmp_path)
    body = "\n".join(
        line for line in netlist.splitlines() if not line.lstrip().startswith("//")
    )
    assert _TIE_CELL not in netlist
    assert _X_CONSTANT_RE.search(body) is None
    assert "netlist_x_constants" not in report["warnings"]["by_category"]
    assert "$func$" not in netlist

    lines = _script_lines(_abs_path(report["script_path"], tmp_path))
    hilomap = lines.index(_HILOMAP_LINE)
    assert lines[hilomap + 1] == "clean"
    assert " stat -liberty " in lines[hilomap + 2]


@requires_engine
def test_tie_cells_with_a_load_survive_the_post_hilomap_clean(tmp_path, monkeypatch):
    """The `clean` removes only what nothing reads: a constant bit that
    drives a real load keeps its tie cell -- one per constant bit, each still
    connected to that load. The count alone would pass with a tie left
    dangling, so both loads are checked: the constant-1 tie's net is the
    `q[0]` flop's `D` net, and the constant-0 tie is written on the `q[5]`
    output port bit itself."""
    _write(tmp_path / "tie_const.v", _TIE_CONST_RTL)
    report = _run(tmp_path, monkeypatch, "tie_const.v", "tie_const")

    assert report["status"] == "ok"
    counts = report["instance_counts_by_type"]
    assert counts[_TIE_CELL] == _LIVE_TIE_COUNT
    assert counts["sky130_fd_sc_hd__dfrtp_1"] == _LIVE_FLOP_COUNT

    netlist = _netlist(report, tmp_path)
    assert netlist.count(_TIE_CELL) == _LIVE_TIE_COUNT
    instances = _instances(netlist)
    ties = [pins for cell, pins in instances if cell == _TIE_CELL]
    assert len(ties) == _LIVE_TIE_COUNT

    # Constant 1 -> the `q[0]` flop's `D` pin, through an internal net.
    hi_nets = [pins["HI"] for pins in ties if "HI" in pins]
    assert len(hi_nets) == 1
    q0_flop = [pins for cell, pins in instances if pins.get("Q") == "q[0]"]
    assert len(q0_flop) == 1
    assert q0_flop[0]["D"] == hi_nets[0]
    assert hi_nets[0] != "q[0]"

    # Constant 0 -> the `q[5]` output port bit, written on the bit itself.
    assert [pins["LO"] for pins in ties if "LO" in pins] == ["q[5]"]


def test_script_runs_clean_after_hilomap_and_before_stat(tmp_path, monkeypatch):
    """The tie-cell tail is `clean` / `setundef -zero` / `hilomap` /
    `clean` / `stat`: the documented `setundef -zero` -> `hilomap` ordering
    is unchanged and the new `clean` sits between `hilomap` and `stat`,
    so neither `instance_count` nor the written netlist carries a dead tie."""
    request_path = _setup_success_env(tmp_path, monkeypatch)
    _stub_yosys_success(monkeypatch)

    report = run_synthesize(request_path)

    tail = _tie_tail(_abs_path(report["script_path"], tmp_path))
    assert tail == [
        "clean",
        "setundef -zero",
        _HILOMAP_LINE,
        "clean",
        next(line for line in tail if " stat -liberty " in line),
    ]


def test_library_without_tie_cell_entry_gets_no_extra_clean(tmp_path, monkeypatch):
    """The extra `clean` lives inside the tie-cell branch only: a library
    with no `_TIE_CELLS` entry gets neither `setundef`, `hilomap` nor the
    `clean` after them, so its script is byte-identical to before #9242."""
    _isolate_pdk(monkeypatch, tmp_path)
    install_root = tmp_path / "install"
    _make_pdk_install(install_root, "acmeA", cell_library="acme_sc_hd")
    monkeypatch.setenv("PDK_ROOT", str(install_root))
    _write(tmp_path / "gcd.v", _GCD_RTL)
    request_path = _write_request(
        tmp_path / "request.json",
        _base_request(pdk={"cell_library": "acme_sc_hd", "corner": "tt_025C_1v80"}),
    )
    _stub_yosys_success(monkeypatch)

    report = run_synthesize(request_path)

    lines = _script_lines(_abs_path(report["script_path"], tmp_path))
    assert lines.count("clean") == 1
    assert "setundef -zero" not in lines
    assert not any(line.startswith("hilomap") for line in lines)
