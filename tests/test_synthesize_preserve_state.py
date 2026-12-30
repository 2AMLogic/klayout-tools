"""``request.synthesis.preserve_state``: keep every flip-flop, latch and state
encoding in the netlist (#12093).

The behaviour tests run a real Yosys (skipped without one), on the generic
target everywhere and on sky130 where its liberty is installed.
"""

import json
import re
import subprocess
from pathlib import Path

import pytest

from klayout_tools import synthesize, synthesize_abc, synthesize_arithmetic
from klayout_tools.cli import main
from klayout_tools.synthesize_state import MEMORY_WARNING_CATEGORY, StateOptions
from test_synthesize import _REAL_SKY130_VARIANT, HAVE_YOSYS, _base_request
from test_synthesize_abc_stages import intercept_stage
from test_synthesize_memory_nordff import _ROM_RTL, _scripts, _setup

pytestmark = pytest.mark.usefixtures("real_build_identity_git")

needs_yosys = pytest.mark.skipif(not HAVE_YOSYS, reason="requires Yosys")

_TARGETS = [
    pytest.param("generic", marks=needs_yosys),
    pytest.param(
        "sky130",
        marks=pytest.mark.skipif(
            not HAVE_YOSYS or _REAL_SKY130_VARIANT is None,
            reason="requires Yosys and Sky130 HD liberty",
        ),
    ),
]

# One of each register `synth` removes, merges or re-encodes by default.
_REGISTERS = """\
  reg a, b, unread, c;
  reg [3:0] part;
  always @(posedge clk) begin
    a <= d; b <= d; unread <= e; c <= 1'b0; part <= {2'b10, d, e};
  end
"""
_DESIGN = f"""\
module bank(input clk, input d, input e, output q, output k);
{_REGISTERS}
  assign q = a & b;
  assign k = c ^ ^part;
endmodule
module top(input clk, input rst_n, input d, input e, input [1:0] go,
           output y, output q, output k, output q2, output k2);
{_REGISTERS}
  reg [1:0] st;
  always @(posedge clk or negedge rst_n)
    if (!rst_n) st <= 2'd0; else case (st)
      2'd0: st <= go[0] ? 2'd1 : 2'd0;
      2'd1: st <= go[1] ? 2'd2 : 2'd0;
      default: st <= 2'd0;
    endcase
  assign y = st == 2'd2;
  assign q = a & b;
  assign k = c ^ ^part;
  bank u_bank(.clk(clk), .d(d), .e(e), .q(q2), .k(k2));
endmodule
"""
_BANK = {"a", "b", "unread", "c", "part[0]", "part[1]", "part[2]", "part[3]"}

# Latches, and flip-flops `opt_dff` removes for reasons other than `D`.
_CONTROLS = """\
module top(input clk, input rst, input set, input en, input d,
           output latch, output held, output unclocked, output tied, output sr);
  reg latch, held, unclocked, tied, sr;
  wire off = 1'b0, on = 1'b1;
  always @* if (en) latch = d;
  always @(posedge clk) held <= held;
  always @(posedge off) unclocked <= d;
  always @(posedge clk or posedge on) if (on) tied <= 1'b0; else tied <= d;
  always @(posedge clk or posedge set or posedge rst)
    if (rst) sr <= 1'b0; else if (set) sr <= 1'b1; else sr <= d;
endmodule
"""

# User-declared state alongside the frontend's private memory-write wires.
_TEMPORARIES = """\
module top(input clk, input we, input a, input [3:0] d,
           output reg [3:0] s, output reg [3:0] rd);
  reg [3:0] mem [0:1];
  function [3:0] inv(input [3:0] x);
    reg [3:0] loc;
    begin loc = ~x; inv = loc; end
  endfunction
  always @(posedge clk) begin
    if (we) mem[a] <= d;
    rd <= mem[a];
    s <= inv(d);
    for (int j = 0; j < 4; j = j + 1) if (we) s[j] <= d[j];
  end
endmodule
"""


def _synthesize(
    tmp_path: Path, rtl: str, target: str, synthesis: dict, name="top.v", **kwargs
) -> dict:
    (tmp_path / ".git").mkdir(exist_ok=True)
    (tmp_path / name).write_text(rtl)
    request = _base_request(sources=[name], hdl_toplevel="top", synthesis=synthesis)
    if target == "generic":
        request["pdk"] = {"cell_library": "generic"}
    else:
        kwargs["pdk_root"], kwargs["pdk_variant"] = _REAL_SKY130_VARIANT
    path = tmp_path / "request.json"
    path.write_text(json.dumps(request))
    return synthesize.run_synthesize(str(path), **kwargs)


def _state_bits(tmp_path: Path, report: dict, target: str) -> dict[str, list[str]]:
    """Per module of the netlist, the name of each bit a flip-flop or latch
    drives (one entry per cell)."""
    netlist = tmp_path / report["netlist_path"]["path"]
    script = [f"read_verilog {netlist}", "proc", "write_json state_bits.json"]
    if target == "sky130":
        root, variant = _REAL_SKY130_VARIANT
        lib = Path(root) / variant / "libs.ref/sky130_fd_sc_hd/lib"
        script.insert(0, f"read_liberty -lib {lib}/sky130_fd_sc_hd__tt_025C_1v80.lib")
    (tmp_path / "read.ys").write_text("\n".join(script) + "\n")
    subprocess.run(
        ["yosys", "-s", "read.ys"], cwd=tmp_path, check=True, capture_output=True
    )
    modules = json.loads((tmp_path / "state_bits.json").read_text())["modules"]
    found = {}
    for module, data in modules.items():
        names = {}
        for wire, net in data["netnames"].items():
            for index, bit in enumerate(net["bits"]):
                if not net["hide_name"]:
                    single = len(net["bits"]) == 1
                    names.setdefault(bit, wire if single else f"{wire}[{index}]")
        bits = [
            names.get(cell["connections"]["Q"][0], "?")
            for cell in data["cells"].values()
            if "Q" in cell["connections"]
        ]
        if bits:
            found[module] = sorted(bits)
    return found


@pytest.mark.parametrize("value", [1, "true", None])
def test_option_must_be_a_boolean(tmp_path, capsys, value):
    path = tmp_path / "request.json"
    path.write_text(json.dumps(_base_request(synthesis={"preserve_state": value})))
    assert main(["synthesize", str(path), "--format", "json"]) == 1
    message = json.loads(capsys.readouterr().err)["error"]["message"]
    assert "request.synthesis.preserve_state must be a boolean" in message


def _without_state_lines(text: str) -> str:
    """A ``preserve_state`` script with everything the option adds taken out."""
    state = StateOptions(preserve_state=True)
    block = "\n".join(state.hide_lines()) + "\n"
    text = text.replace(block, "")
    for line in state.restore_lines():
        text = text.replace(line + "\n", "")
    return text.replace(" -nofsm", "")


@pytest.mark.parametrize(
    "mapping",
    [{}, {"abc_fast": True}, {"abc_script": "map.abc"}, {"abc_timeout_s": 5}],
    ids=["default", "abc_fast", "abc_script", "staged"],
)
def test_option_changes_only_its_own_script_lines(tmp_path, monkeypatch, mapping):
    path = _setup(tmp_path, monkeypatch)
    (tmp_path / "map.abc").write_text("strash\nmap\n")
    monkeypatch.setattr(synthesize, "_abc_supports_option", lambda _: True)
    if "abc_timeout_s" in mapping:
        intercept_stage(monkeypatch, fail_stage=None)
    request = json.loads(path.read_text())
    reports, scripts = {}, {}
    for name, extra in (
        ("absent", {}),
        ("off", {"preserve_state": False}),
        ("on", {"preserve_state": True}),
    ):
        path.write_text(json.dumps({**request, "synthesis": {**mapping, **extra}}))
        reports[name] = synthesize.run_synthesize(str(path))
        scripts[name] = _scripts(tmp_path, reports[name])

    assert scripts["off"] == scripts["absent"]
    assert not any(
        "-nofsm" in text or "chtype" in text for text in scripts["off"].values()
    )
    assert "netlist_name_map" not in reports["absent"]
    assert "netlist_name_map" not in reports["off"]
    assert "preserve_state" not in reports["off"]["synthesis"]
    assert reports["on"]["synthesis"]["preserve_state"] is True
    assert reports["on"]["fsm_encoding_path"] is None
    assert {
        name: _without_state_lines(text) for name, text in scripts["on"].items()
    } == {
        name: re.sub(r" -encfile \S+", "", text)
        for name, text in scripts["off"].items()
    }

    every = "\n".join(scripts["on"].values())
    synths = [line for line in every.splitlines() if line.startswith("synth ")]
    assert synths and all(" -nofsm" in line for line in synths)
    assert "-encfile" not in every
    # The flip-flops are restored after the last `opt` pass, ahead of mapping.
    restore = StateOptions(preserve_state=True).restore_lines()[0]
    mapping_script = scripts["on"]["synth_gcd.ys"]
    assert restore in mapping_script
    assert mapping_script.index(restore) < mapping_script.index("dfflibmap ")
    assert mapping_script.rfind("\nopt ") < mapping_script.index(restore)


def test_arithmetic_and_order_trials_carry_the_option(tmp_path, monkeypatch):
    path = _setup(
        tmp_path,
        monkeypatch,
        synthesis={"preserve_state": True},
        arithmetic={"adders": "auto", "candidates": ["ripple"], "verify_adders": False},
    )
    monkeypatch.setattr(synthesize_arithmetic, "_probe_add_widths", lambda **kw: [16])
    report = synthesize.run_synthesize(str(path), order_sensitivity=2)

    hide = "\n".join(StateOptions(preserve_state=True).hide_lines())
    mapping = {
        name: text
        for name, text in _scripts(tmp_path, report).items()
        if Path(name).name == "synth_gcd.ys"
    }
    assert any("variant_" in name for name in mapping), sorted(mapping)
    assert len({Path(name).parent for name in mapping}) >= 3, sorted(mapping)
    # Right after `proc`, ahead of the arithmetic path's own `opt_clean`.
    assert all(f"\nproc\n{hide}\n" in text for text in mapping.values())


def test_a_stale_fsm_encoding_map_is_not_reported(tmp_path):
    netlist = tmp_path / "top_synth.v"
    stale = tmp_path / "top_fsm.enc"
    stale.write_text(".fsm top st\n")
    synthesize._write_script(
        script_path=str(tmp_path / "synth_top.ys"),
        sources=[str(tmp_path / "top.v")],
        hdl_toplevel="top",
        liberty_path="",
        stats_path=str(tmp_path / "stats.json"),
        netlist_path=str(netlist),
        state=StateOptions(preserve_state=True),
    )
    assert not stale.exists()
    assert synthesize_abc.fsm_encoding_artifact(
        str(netlist), "top", repo_root=None
    ) == (None, None)


@pytest.mark.parametrize("target", _TARGETS)
def test_every_register_bit_survives_in_top_and_submodule(tmp_path, target):
    report = _synthesize(
        tmp_path,
        _DESIGN,
        target,
        {"preserve_state": True},
        verify_equivalence=True,
        equiv_engine="yosys-sequential",
    )
    # The FSM register keeps its RTL width, and (equivalence pairs it by name,
    # with no encoding map) its RTL encoding.
    assert _state_bits(tmp_path, report, target) == {
        "bank": sorted(_BANK),
        "top": sorted(_BANK | {"st[0]", "st[1]"}),
    }
    assert report["equivalence"]["status"] == "equivalent"
    assert report["fsm_encoding_path"] is None
    assert report["warnings"]["by_category"] == {}


@needs_yosys
def test_default_synthesis_does_lose_registers(tmp_path):
    """The control for the test above: the design does exercise removal."""
    report = _synthesize(tmp_path, _DESIGN, "generic", {})
    bits = _state_bits(tmp_path, report, "generic")
    assert len(bits["bank"]) < len(_BANK)
    assert len(bits["top"]) != len(_BANK) + 2


@pytest.mark.parametrize("target", _TARGETS)
@pytest.mark.parametrize("mapping", [{}, {"abc_timeout_s": 60}], ids=["one", "staged"])
def test_latches_and_control_tied_flip_flops_survive(tmp_path, target, mapping):
    report = _synthesize(
        tmp_path, _CONTROLS, target, {"preserve_state": True, **mapping}
    )
    assert _state_bits(tmp_path, report, target) == {
        "top": ["held", "latch", "sr", "tied", "unclocked"]
    }
    assert report["structural"]["latches"] == 1


@pytest.mark.parametrize("target", _TARGETS)
def test_clocked_variables_survive_but_memory_write_temporaries_do_not(
    tmp_path, target
):
    report = _synthesize(
        tmp_path, _TEMPORARIES, target, {"preserve_state": True}, name="top.sv"
    )
    bits = _state_bits(tmp_path, report, target)["top"]
    words = [bit for bit in bits if bit.startswith("mem")]
    assert len(words) == 8, bits
    # write_verilog gives the private for-header wire a numbered name.
    header = next(bit.split("[")[0] for bit in bits if re.fullmatch(r"_\d+_\[0\]", bit))
    result = next(
        bit.removesuffix(".$result[0]") for bit in bits if bit.endswith(".$result[0]")
    )
    assert result.startswith("inv$func$top.sv:")
    vectors = ["rd", "s", *(f"{result}.{var}" for var in ("$result", "x", "loc"))]
    expected = [f"{name}[{i}]" for name in vectors for i in range(4)]
    assert bits == sorted(words + expected + [f"{header}[{i}]" for i in range(32)])
    assert report["warnings"]["by_category"] == {MEMORY_WARNING_CATEGORY: 1}


@pytest.mark.parametrize("target", _TARGETS)
def test_a_latch_nothing_reads_is_not_kept(tmp_path, target):
    """A temporary and a loop variable assigned in one branch of `always @*`
    infer latches no one reads; the latch `held` is read."""
    rtl = """module top(input en, input a, input b, output reg y, output reg held);
  integer i;
  reg tmp;
  always @* begin
    y = 1'b0;
    if (en) for (i = 0; i < 1; i = i + 1) begin tmp = a ^ b; y = tmp; end
  end
  always @* if (en) held = a;
endmodule
"""
    report = _synthesize(tmp_path, rtl, target, {"preserve_state": True})
    assert _state_bits(tmp_path, report, target) == {"top": ["held"]}
    assert report["structural"]["latches"] == 1


@needs_yosys
def test_an_unread_memory_array_is_still_disclosed(tmp_path):
    rtl = """module top(input clk, input a, input d, output reg q);
  reg unused [0:1];
  always @(posedge clk) begin unused[a] <= d; q <= d; end
endmodule
"""
    report = _synthesize(tmp_path, rtl, "generic", {"preserve_state": True})
    assert report["memory_mapping"]["status"] == "optimized_away"
    assert report["warnings"]["by_category"][MEMORY_WARNING_CATEGORY] == 1


@pytest.mark.parametrize("target", _TARGETS)
@pytest.mark.parametrize("nordff", [False, True], ids=["alone", "with_nordff"])
def test_register_addressing_a_rom_stays(tmp_path, target, nordff):
    rtl = _ROM_RTL.replace("module t(", "module top(")
    report = _synthesize(
        tmp_path, rtl, target, {"preserve_state": True, "memory_nordff": nordff}
    )
    assert _state_bits(tmp_path, report, target) == {
        "top": [f"s[{index}]" for index in range(4)]
    }


@pytest.mark.skipif(
    not HAVE_YOSYS or _REAL_SKY130_VARIANT is None,
    reason="requires Yosys and Sky130 HD liberty",
)
def test_a_library_flip_flop_the_rtl_instantiates_stays(tmp_path):
    rtl = """module top(input clk, input d);
  wire unread;
  sky130_fd_sc_hd__dfxtp_1 u(.CLK(clk), .D(d), .Q(unread));
endmodule
"""
    report = _synthesize(tmp_path, rtl, "sky130", {"preserve_state": True})
    assert report["instance_counts_by_type"] == {"sky130_fd_sc_hd__dfxtp_1": 1}


@needs_yosys
def test_abc_timeout_checkpoint_names_real_cells(tmp_path):
    report = _synthesize(
        tmp_path,
        _DESIGN,
        "generic",
        {"preserve_state": True, "abc_timeout_s": 0.000001},
    )
    assert report["reason"] == "abc_timeout"
    assert report["synthesis"]["preserve_state"] is True
    netlist = tmp_path / report["partial"]["netlist_path"]["path"]
    assert "__klt" not in netlist.read_text()
    assert not any("__klt" in cell for cell in report["partial"]["cell_counts"])


@needs_yosys
def test_check_and_rerun_reproduce_the_option(tmp_path):
    report = _synthesize(tmp_path, _DESIGN, "generic", {"preserve_state": True})
    committed = tmp_path / "committed.json"
    committed.write_text(json.dumps(report))
    path = tmp_path / "request.json"

    netlist = str(tmp_path / report["netlist_path"]["path"])
    check = synthesize.check_synthesize_report(
        str(committed), str(path), netlist_override=netlist
    )
    assert check["status"] == "match", check
    rerun = synthesize.rerun_synthesize_report(str(committed), str(path))
    assert rerun["status"] == "match", rerun
    assert rerun["fresh"]["synthesis"]["preserve_state"] is True

    request = json.loads(path.read_text())
    request["synthesis"] = {"preserve_state": False}
    path.write_text(json.dumps(request))
    check = synthesize.check_synthesize_report(
        str(committed), str(path), netlist_override=netlist
    )
    assert [c["field"] for c in check["checks"] if not c["match"]] == ["synthesis"]


def test_a_non_boolean_committed_value_never_matches():
    recorded = {**synthesize_abc.DEFAULT_MAPPING.report(), "preserve_state": 1}
    assert synthesize_abc.mapping_check({"synthesis": recorded}, None)["match"] is False
