"""``request.synthesis.memory_nordff``: keep flip-flops out of memory and ROM
read ports, so ``klt equiv``'s register-transition check can map them (#11130).
"""

import json
import subprocess
from pathlib import Path

import pytest

from klayout_tools import synthesize, synthesize_abc, synthesize_arithmetic
from klayout_tools.cli import main
from klayout_tools.equiv import run_equiv
from test_synthesize import (
    _REAL_SKY130_VARIANT,
    HAVE_YOSYS,
    _base_request,
    _setup_success_env,
    _stub_yosys_success,
)
from test_synthesize_abc_stages import intercept_stage

pytestmark = pytest.mark.usefixtures("real_build_identity_git")

# A 4-bit address register in front of a 16-entry, 8-bit `case` table: Yosys
# infers a ROM and merges the register into its read port, leaving 10
# flip-flops where the RTL has 4.
_ROM_RTL = """module t(input clk, input [1:0] a, output reg [7:0] y);
  reg [3:0] s;
  always @(posedge clk) s <= {a, s[3:2]};
  always @* case (s)
    4'd0: y=8'h63; 4'd1: y=8'h7c; 4'd2: y=8'h77; 4'd3: y=8'h7b;
    4'd4: y=8'hf2; 4'd5: y=8'h6b; 4'd6: y=8'h6f; 4'd7: y=8'hc5;
    4'd8: y=8'h30; 4'd9: y=8'h01; 4'd10: y=8'h67; 4'd11: y=8'h2b;
    4'd12: y=8'hfe; 4'd13: y=8'hd7; 4'd14: y=8'hab; default: y=8'h76;
  endcase
endmodule
"""


def _setup(tmp_path, monkeypatch, **fields) -> Path:
    monkeypatch.delenv("KLT_YOSYS_TIMEOUT_S", raising=False)
    (tmp_path / ".git").mkdir(exist_ok=True)
    path = Path(_setup_success_env(tmp_path, monkeypatch))
    path.write_text(json.dumps({**json.loads(path.read_text()), **fields}))
    _stub_yosys_success(monkeypatch)
    return path


def _scripts(tmp_path: Path, report: dict) -> dict[str, str]:
    """Every ``.ys`` the run wrote, trial directories included, keyed by the
    run-relative name, with the run directory's own name removed."""
    run_dir = (tmp_path / report["netlist_path"]["path"]).parent
    return {
        str(path.relative_to(run_dir)): path.read_text().replace(run_dir.name, "RUN")
        for path in sorted(run_dir.rglob("*.ys"))
    }


def _synth_commands(scripts: dict[str, str]) -> dict[str, list[str]]:
    found = {
        name: [line for line in text.splitlines() if line.startswith("synth ")]
        for name, text in scripts.items()
    }
    return {name: lines for name, lines in found.items() if lines}


@pytest.mark.parametrize("value", [1, "true", None])
def test_option_must_be_a_boolean(tmp_path, capsys, value):
    path = tmp_path / "request.json"
    path.write_text(
        json.dumps(_base_request(synthesis={"memory_nordff": value})),
    )
    assert main(["synthesize", str(path), "--format", "json"]) == 1
    message = json.loads(capsys.readouterr().err)["error"]["message"]
    assert "request.synthesis.memory_nordff must be a boolean" in message


@pytest.mark.parametrize(
    "mapping",
    [{}, {"abc_fast": True}, {"abc_script": "map.abc"}, {"abc_timeout_s": 5}],
    ids=["default", "abc_fast", "abc_script", "staged"],
)
def test_option_adds_only_the_flag_to_every_synth_line(tmp_path, monkeypatch, mapping):
    path = _setup(tmp_path, monkeypatch)
    (tmp_path / "map.abc").write_text("strash\nmap\n")
    monkeypatch.setattr(synthesize, "_abc_supports_option", lambda _: True)
    if "abc_timeout_s" in mapping:
        intercept_stage(monkeypatch, fail_stage=None)
    request = json.loads(path.read_text())
    reports, scripts = {}, {}
    for name, extra in (("off", {}), ("on", {"memory_nordff": True})):
        path.write_text(json.dumps({**request, "synthesis": {**mapping, **extra}}))
        reports[name] = synthesize.run_synthesize(str(path))
        scripts[name] = _scripts(tmp_path, reports[name])

    assert "memory_nordff" not in reports["off"]["synthesis"]
    assert reports["on"]["synthesis"]["memory_nordff"] is True
    assert not any("-nordff" in text for text in scripts["off"].values())
    commands = _synth_commands(scripts["on"])
    mapping_script = (
        "synth_gcd.pre_abc.ys" if "abc_timeout_s" in mapping else "synth_gcd.ys"
    )
    assert {mapping_script, "gcd_memory_evidence.ys"} <= set(commands)
    assert all(" -nordff" in line for lines in commands.values() for line in lines)
    # Issue #10176: the FSM encoding map is still requested beside the flag.
    assert all(" -encfile " in line for line in commands[mapping_script])
    # Nothing but the flag differs, in any script of the run.
    assert {
        name: text.replace(" -nordff", "") for name, text in scripts["on"].items()
    } == scripts["off"]


def test_arithmetic_and_order_trials_carry_the_flag(tmp_path, monkeypatch):
    path = _setup(
        tmp_path,
        monkeypatch,
        synthesis={"memory_nordff": True},
        arithmetic={"adders": "auto", "candidates": ["ripple"], "verify_adders": False},
    )
    monkeypatch.setattr(synthesize_arithmetic, "_probe_add_widths", lambda **kw: [16])
    report = synthesize.run_synthesize(str(path), order_sensitivity=2)

    commands = _synth_commands(_scripts(tmp_path, report))
    mapping_scripts = [n for n in commands if Path(n).name == "synth_gcd.ys"]
    # The production script, at least one adder trial and one order variant.
    assert len({Path(n).parent for n in mapping_scripts}) >= 3, sorted(commands)
    assert any("variant_" in name for name in mapping_scripts), sorted(commands)
    assert all(" -nordff" in line for lines in commands.values() for line in lines)


def test_check_compares_the_option(tmp_path, monkeypatch):
    path = _setup(tmp_path, monkeypatch, synthesis={"memory_nordff": True})
    report = synthesize.run_synthesize(str(path))
    committed = tmp_path / "committed.json"
    committed.write_text(json.dumps(report))
    check = synthesize.check_synthesize_report(str(committed), str(path))
    assert check["status"] == "match"

    request = json.loads(path.read_text())
    request["synthesis"] = {"memory_nordff": False}
    path.write_text(json.dumps(request))
    check = synthesize.check_synthesize_report(str(committed), str(path))
    assert [c["field"] for c in check["checks"] if not c["match"]] == ["synthesis"]


def test_a_non_boolean_committed_value_never_matches():
    recorded = {**synthesize_abc.DEFAULT_MAPPING.report(), "memory_nordff": 1}
    assert synthesize_abc.mapping_check({"synthesis": recorded}, None)["match"] is False


@pytest.mark.skipif(not HAVE_YOSYS, reason="requires Yosys")
@pytest.mark.parametrize("fast", [None, "inline"])
def test_real_yosys_keeps_the_address_register(tmp_path, fast):
    (tmp_path / "rom.v").write_text(_ROM_RTL)
    counts = {}
    for nordff in (False, True):
        script = [
            "read_verilog rom.v",
            "hierarchy -check -top t",
            *synthesize_abc.synth_lines("t", fast, memory_nordff=nordff),
            "tee -q -o stats.json stat -json -top t",
        ]
        (tmp_path / "synth.ys").write_text("\n".join(script) + "\n")
        subprocess.run(
            ["yosys", "-s", "synth.ys"], cwd=tmp_path, check=True, capture_output=True
        )
        stats = json.loads((tmp_path / "stats.json").read_text())
        cells = stats["design"]["num_cells_by_type"]
        counts[nordff] = sum(n for cell, n in cells.items() if "DFF" in cell)
    assert counts == {False: 10, True: 4}


@pytest.mark.skipif(
    not HAVE_YOSYS or _REAL_SKY130_VARIANT is None,
    reason="requires Yosys and Sky130 HD liberty",
)
def test_real_synthesis_netlist_passes_the_register_map(tmp_path):
    root, variant = _REAL_SKY130_VARIANT
    (tmp_path / ".git").mkdir()
    (tmp_path / "rom.v").write_text(_ROM_RTL)
    # One changed table entry: stage 1 cannot close, so the register-transition
    # check has to run.
    (tmp_path / "changed.v").write_text(_ROM_RTL.replace("8'h63", "8'h62"))
    lib = (
        Path(root) / variant / "libs.ref/sky130_fd_sc_hd/lib"
    ) / "sky130_fd_sc_hd__tt_025C_1v80.lib"
    checks = {}
    for name, synthesis, flip_flops in (
        ("default", {}, 10),
        ("single", {"memory_nordff": True}, 4),
        ("staged", {"memory_nordff": True, "abc_timeout_s": 60}, 4),
    ):
        path = tmp_path / f"{name}.json"
        path.write_text(
            json.dumps(
                _base_request(sources=["rom.v"], hdl_toplevel="t", synthesis=synthesis)
            )
        )
        report = synthesize.run_synthesize(
            str(path), pdk_root=root, pdk_variant=variant
        )
        cells = report["instance_counts_by_type"]
        assert cells["sky130_fd_sc_hd__dfxtp_1"] == flip_flops
        netlist = tmp_path / report["netlist_path"]["path"]
        equiv_request = tmp_path / f"{name}.equiv.json"
        equiv_request.write_text(
            json.dumps(
                {
                    "gold": {"sources": ["changed.v"], "top": "t"},
                    "gate": {
                        "sources": [str(netlist)],
                        "top": "t",
                        "liberty": str(lib),
                    },
                    "engine": "yosys-sequential",
                }
            )
        )
        checks[name] = run_equiv(str(equiv_request))

    assert checks["default"]["transition_check"]["status"] == "unsupported"
    assert "memory_nordff" in checks["default"]["transition_check"]["reason"]
    for name in ("single", "staged"):
        assert checks[name]["status"] == "counterexample"
        assert checks[name]["transition_check"]["registers"] == {
            "gold": 4,
            "gate": 4,
            "mapped": 4,
        }
