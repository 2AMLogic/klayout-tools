"""Pins the delay-oriented mapping script documented under "ABC mapping
effort" in ``docs/cli/synthesize.md`` (issue #10909) against real Yosys and
the gf180mcu 7t5v0 liberty.

Yosys's default Liberty script can share one gate between two complementary D
inputs and hang an inverter on a register's own Q, which puts that register's
feedback path two cells deep. The documented ``synthesis.abc_script`` keeps
``q``'s D one cell from Q. The real-engine test is optional: it skips unless
``yosys`` and the gf180mcu 7t5v0 ``tt_025C_3v30`` liberty are installed. The
two netlist shapes it tells apart are checked hermetically below, on the
netlists Yosys 0.67+post produced for this design, so that logic runs on every
machine.
"""

import hashlib
import json
import shutil
from pathlib import Path

import pytest

from klayout_tools import pdk as pdk_module
from klayout_tools.synthesize import run_synthesize
from klayout_tools.verilog_netlist import parse_gate_level_verilog

_CELL_LIBRARY = "gf180mcu_fd_sc_mcu7t5v0"
_CORNER = "tt_025C_3v30"
HAVE_YOSYS = shutil.which("yosys") is not None

_DELAY_MAP_ABC = "strash\ndch -f\nmap -p\nbuffer\nupsize\ndnsize\nstime -p\n"
_TOGGLE_V = """module toggle(input clk, input rst_n, output reg q, output reg qn);
  always @(posedge clk) begin
    q <= rst_n & ~q;
    qn <= ~(rst_n & ~q);
  end
endmodule
"""

_HEADER = """\
module toggle(clk, rst_n, q, qn);
  input clk;
  wire clk;
  input rst_n;
  wire rst_n;
  output q;
  wire q;
  output qn;
  wire qn;
"""


def _netlist(cells: str) -> str:
    return _HEADER + cells + "endmodule\n"


_DEFAULT_MAPPING_NETLIST = _netlist(
    """\
  wire _0_;
  wire _1_;
  wire _2_;
  gf180mcu_fd_sc_mcu7t5v0__clkinv_1 _3_ (
    .I(q),
    .ZN(_2_)
  );
  gf180mcu_fd_sc_mcu7t5v0__nand2_1 _4_ (
    .A1(_2_),
    .A2(rst_n),
    .ZN(_1_)
  );
  gf180mcu_fd_sc_mcu7t5v0__and2_1 _5_ (
    .A1(_2_),
    .A2(rst_n),
    .Z(_0_)
  );
  gf180mcu_fd_sc_mcu7t5v0__dffq_1 _6_ (
    .CLK(clk),
    .D(_0_),
    .Q(q)
  );
  gf180mcu_fd_sc_mcu7t5v0__dffq_1 _7_ (
    .CLK(clk),
    .D(_1_),
    .Q(qn)
  );
"""
)

_DELAY_MAP_NETLIST = _netlist(
    """\
  wire _0_;
  wire _1_;
  wire _2_;
  wire _3_;
  gf180mcu_fd_sc_mcu7t5v0__inv_2 _4_ (
    .I(q),
    .ZN(_2_)
  );
  gf180mcu_fd_sc_mcu7t5v0__nand2_1 _5_ (
    .A1(_2_),
    .A2(rst_n),
    .ZN(_1_)
  );
  gf180mcu_fd_sc_mcu7t5v0__inv_2 _6_ (
    .I(rst_n),
    .ZN(_3_)
  );
  gf180mcu_fd_sc_mcu7t5v0__nor2_2 _7_ (
    .A1(_3_),
    .A2(q),
    .ZN(_0_)
  );
  gf180mcu_fd_sc_mcu7t5v0__dffq_1 _8_ (
    .CLK(clk),
    .D(_0_),
    .Q(q)
  );
  gf180mcu_fd_sc_mcu7t5v0__dffq_1 _9_ (
    .CLK(clk),
    .D(_1_),
    .Q(qn)
  );
"""
)

_OUTPUT_PINS = ("Q", "Z", "ZN")


def _q_to_d_depth(module: dict, q: str) -> int | None:
    """Number of cells on the shortest combinational path from a flop's own
    ``q`` output to its D: 1 when D is one cell from Q, more when cells sit
    between them, ``None`` when ``q`` does not feed its own D."""
    loads = {}
    for cell in module["instances"]:
        if "Q" in cell["connections"]:
            continue
        for pin, net in cell["connections"].items():
            if pin not in _OUTPUT_PINS:
                loads.setdefault(net, []).append(cell)
    (flop,) = [c for c in module["instances"] if c["connections"].get("Q") == q]
    d = flop["connections"]["D"]
    frontier, depth, seen = [q], 0, set()
    while frontier:
        depth += 1
        following = []
        for net in frontier:
            for cell in loads.get(net, ()):
                if cell["name"] in seen:
                    continue
                seen.add(cell["name"])
                outputs = [
                    n for pin, n in cell["connections"].items() if pin in _OUTPUT_PINS
                ]
                if d in outputs:
                    return depth
                following += outputs
        frontier = following
    return None


@pytest.mark.parametrize(
    ("netlist", "depth"),
    [
        (_DEFAULT_MAPPING_NETLIST, 2),
        (_DELAY_MAP_NETLIST, 1),
    ],
    ids=["default-script", "delay-map-script"],
)
def test_q_to_d_depth_tells_the_two_mappings_apart(netlist, depth):
    (top,) = parse_gate_level_verilog(netlist)
    assert _q_to_d_depth(top, "q") == depth
    assert _q_to_d_depth(top, "qn") is None


def _find_gf180_install() -> tuple[str, str] | None:
    """``(root, variant)`` of an install shipping the liberty the documented
    request names, preferring gf180mcuD, or ``None``."""
    found = []
    for install in pdk_module.list_pdks()["installs"]:
        for variant in install["variants"]:
            liberty = Path(
                install["root"],
                variant["name"],
                "libs.ref",
                _CELL_LIBRARY,
                "lib",
                f"{_CELL_LIBRARY}__{_CORNER}.lib",
            )
            try:
                shipped = liberty.is_file()
            except OSError:
                shipped = False
            if shipped:
                found.append((install["root"], variant["name"]))
    found.sort(key=lambda rv: rv[1] != "gf180mcuD")
    return found[0] if found else None


@pytest.mark.skipif(not HAVE_YOSYS, reason="yosys is not installed")
def test_documented_script_keeps_q_one_cell_from_its_d(tmp_path, monkeypatch):
    located = _find_gf180_install()
    if located is None:
        pytest.skip(
            f"no PDK install ships {_CELL_LIBRARY} ({_CORNER}); install gf180mcu "
            "(e.g. `volare enable --pdk gf180mcu`) and set PDK_ROOT/PDK"
        )
    root, variant = located
    monkeypatch.setenv("PDK_ROOT", root)
    monkeypatch.setenv("PDK", variant)
    (tmp_path / ".git").mkdir()
    (tmp_path / "toggle.v").write_text(_TOGGLE_V, encoding="utf-8")
    (tmp_path / "delay_map.abc").write_text(_DELAY_MAP_ABC, encoding="utf-8")
    request = tmp_path / "request.json"
    request.write_text(
        json.dumps(
            {
                "schema": "klt.synthesize.request/1",
                "engine": "yosys",
                "sources": ["toggle.v"],
                "hdl_toplevel": "toggle",
                "pdk": {"cell_library": _CELL_LIBRARY, "corner": _CORNER},
                "constraints": {"clock_period_ns": 1.0},
                "synthesis": {"abc_script": "delay_map.abc"},
            }
        ),
        encoding="utf-8",
    )

    report = run_synthesize(
        str(request),
        pdk_root=root,
        pdk_variant=variant,
        verify_equivalence=True,
        equiv_engine="yosys-sequential",
    )

    assert report["status"] == "ok"
    script = {
        "path": "delay_map.abc",
        "sha256": hashlib.sha256(_DELAY_MAP_ABC.encode()).hexdigest(),
    }
    assert report["synthesis"] == {
        "abc_fast": False,
        "abc_script": script,
        "reduced_passes": ["liberty"],
    }
    assert report["provenance"]["abc_script"] == script
    assert report["timing"]["critical_path_ps"] > 0
    assert report["equivalence"]["engine"] == "yosys-sequential"
    assert report["equivalence"]["status"] == "equivalent"
    netlist = report["netlist_path"]
    assert netlist["scope"] == "repo", netlist
    (top,) = parse_gate_level_verilog(
        (tmp_path / netlist["path"]).read_text(encoding="utf-8")
    )
    assert _q_to_d_depth(top, "q") == 1
