"""Request-level ABC mapping choices and the evidence that records them."""

import hashlib
import io
import json
import re
import shutil
import sys
from copy import deepcopy
from pathlib import Path

import pytest

from klayout_tools import pdk, synthesize, synthesize_abc, synthesize_abc_timing
from klayout_tools.cli import main
from test_signoff import _synth_item_1, _synthesize_envelope
from test_synthesize import (
    _REAL_SKY130_VARIANT,
    HAVE_YOSYS,
    _base_request,
    _macro_success_env,
    _setup_success_env,
    _stub_yosys_success,
)

pytestmark = pytest.mark.usefixtures("real_build_identity_git")


def _setup(tmp_path, monkeypatch, mapping):
    (tmp_path / ".git").mkdir(exist_ok=True)
    path = Path(_setup_success_env(tmp_path, monkeypatch))
    request = json.loads(path.read_text())
    request["synthesis"] = mapping
    path.write_text(json.dumps(request))
    _stub_yosys_success(monkeypatch)
    return path


@pytest.mark.parametrize(
    ("mapping", "field"),
    [
        ([], "synthesis"),
        ({"abc_fast": 1}, "abc_fast"),
        ({"abc_script": "missing.abc"}, "abc_script"),
        ({"abc_script": "."}, "abc_script"),
        ({"abc_script": ""}, "abc_script"),
        ({"abc_fast": True, "abc_script": "abc"}, "abc_script"),
        ({"typo": True}, "typo"),
    ],
)
def test_invalid_mapping_is_a_request_error(tmp_path, capsys, mapping, field):
    path = tmp_path / "request.json"
    path.write_text(json.dumps(_base_request(synthesis=mapping)))
    assert main(["synthesize", str(path), "--format", "json"]) == 1
    assert field in json.loads(capsys.readouterr().err)["error"]["message"]


@pytest.mark.parametrize(
    ("native", "generic"),
    [(True, "abc -fast"), (False, "abc -script +strash;dretime;map")],
)
def test_fast_replaces_both_mapping_passes(tmp_path, monkeypatch, native, generic):
    path = _setup(tmp_path, monkeypatch, {"abc_fast": True})
    monkeypatch.setattr(
        synthesize, "_abc_supports_option", lambda opt: opt != "-fast" or native
    )
    report = synthesize.run_synthesize(str(path))
    script = (tmp_path / report["script_path"]["path"]).read_text()
    assert re.search(
        r"^synth -noabc -top gcd -encfile \S+_fsm\.enc\n"
        rf"{re.escape(generic)}\nopt -fast\n",
        script,
        re.MULTILINE,
    )
    assert (
        " -script +strash;dretime;map;cleanup;buffer;upsize;dnsize;stime,-p -constr "
        in script
    )
    assert report["synthesis"] == {
        "abc_fast": True,
        "abc_script": None,
        "reduced_passes": ["synth_internal", "liberty"],
    }


def test_custom_script_hash_and_replay(tmp_path, monkeypatch):
    path = _setup(tmp_path, monkeypatch, {"abc_script": "+custom map.abc"})
    script_path = tmp_path / "+custom map.abc"
    script_path.write_bytes(b"strash\nmap\n")
    report = synthesize.run_synthesize(str(path))
    script = (tmp_path / report["script_path"]["path"]).read_text()
    assert "synth -top gcd -encfile " in script and "abc -fast" not in script
    assert " -script " in script
    recorded = report["synthesis"]
    assert recorded["abc_script"] == {
        "path": script_path.name,
        "sha256": hashlib.sha256(script_path.read_bytes()).hexdigest(),
    }
    assert recorded["reduced_passes"] == ["liberty"]
    assert report["provenance"]["abc_script"] == recorded["abc_script"]
    committed = tmp_path / "report.json"
    committed.write_text(json.dumps(report))
    assert (
        synthesize.check_synthesize_report(str(committed), str(path))["status"]
        == "match"
    )
    assert (
        synthesize.rerun_synthesize_report(str(committed), str(path))["status"]
        == "match"
    )
    script_path.write_bytes(b"strash\nmap -a\n")
    check = synthesize.check_synthesize_report(str(committed), str(path))
    assert [c["field"] for c in check["checks"] if not c["match"]] == ["synthesis"]


def test_original_script_golden(tmp_path):
    out = tmp_path / "golden.ys"
    synthesize._write_script(
        script_path=str(out),
        sources=["unit.v"],
        hdl_toplevel="unit",
        liberty_path="cells.lib",
        netlist_path="unit_net.v",
        stats_path="out.json",
    )
    assert out.read_bytes() == (
        b"read_liberty -lib cells.lib\nread_verilog -nowb unit.v\n"
        b"setattr -mod -unset whitebox =A:whitebox\n"
        b"hierarchy -check -top unit\n"
        b"proc\nsetattr -set keep 1 w:* a:keep %i %ci1:+[Q] c:* %i\n"
        b"synth -top unit -encfile unit_fsm.enc\ndfflibmap -liberty cells.lib\n"
        b"abc -liberty cells.lib\nclean\n"
        b"tee -q -o out.json stat -liberty cells.lib -json -top unit\n"
        b"write_verilog -noattr unit_net.v\n"
    )


def test_cheap_check_validates_custom_disclosure(tmp_path, monkeypatch):
    path = _setup(tmp_path, monkeypatch, {"abc_script": "map.abc"})
    (tmp_path / "map.abc").write_text("strash\nmap\n")
    report = synthesize.run_synthesize(str(path))
    disclosure = report["synthesis"]
    digest = disclosure["abc_script"]["sha256"]
    committed = tmp_path / "report.json"
    for malformed in (
        {"abc_fast": False, "abc_script_sha256": digest},
        {**disclosure, "abc_script": {"sha256": digest}},
        {**disclosure, "abc_script": {"path": "", "sha256": digest}},
        {**disclosure, "abc_script": {"path": "/map.abc", "sha256": digest}},
        {**disclosure, "reduced_passes": []},
        {k: v for k, v in disclosure.items() if k != "reduced_passes"},
    ):
        committed.write_text(json.dumps({**report, "synthesis": malformed}))
        check = synthesize.check_synthesize_report(str(committed), str(path))
        assert [c["field"] for c in check["checks"] if not c["match"]] == ["synthesis"]
    # The path is disclosure. Identity follows script content when a file moves.
    disclosure["abc_script"]["path"] = "elsewhere.abc"
    committed.write_text(json.dumps(report))
    assert (
        synthesize.check_synthesize_report(str(committed), str(path))["status"]
        == "match"
    )


def test_mapping_changed_from_legacy_is_drift(tmp_path, monkeypatch):
    path = _setup(tmp_path, monkeypatch, {"abc_fast": True})
    request = json.loads(path.read_text())
    del request["synthesis"]
    path.write_text(json.dumps(request))
    legacy = synthesize.run_synthesize(str(path))
    assert "synthesis" not in legacy
    assert "abc_script" not in legacy["provenance"]
    committed = tmp_path / "committed.json"
    committed.write_text(json.dumps(legacy))
    for mapping, expected in (
        ({"abc_fast": False}, "match"),
        ({"abc_fast": True}, "drifted"),
    ):
        request["synthesis"] = mapping
        path.write_text(json.dumps(request))
        assert (
            synthesize.check_synthesize_report(str(committed), str(path))["status"]
            == expected
        )


def test_custom_mapping_from_stdin_resolves_against_cwd(tmp_path, monkeypatch, capsys):
    path = _setup(tmp_path, monkeypatch, {"abc_script": "+custom script"})
    (tmp_path / "+custom script").write_text("strash\nmap\n")
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(sys, "stdin", io.StringIO(path.read_text()))
    assert main(["synthesize", "-", "--format", "json"]) == 0
    report = json.loads(capsys.readouterr().out)
    assert report["synthesis"]["abc_script"]["path"] == "+custom script"


def test_signoff_synthesis_citation_discloses_effort(tmp_path):
    envelope = _synthesize_envelope()
    assert "synthesis" not in _synth_item_1(tmp_path, envelope)["citation"]
    envelope["synthesis"] = {
        "abc_fast": True,
        "abc_script": None,
        "reduced_passes": ["synth_internal", "liberty"],
    }
    item = _synth_item_1(tmp_path, envelope)
    assert item["status"] == "met"
    assert item["citation"]["synthesis"] == envelope["synthesis"]


@pytest.mark.skipif(
    not HAVE_YOSYS or _REAL_SKY130_VARIANT is None,
    reason="requires real Yosys and Sky130 HD liberty",
)
def test_real_custom_script_must_map_adder_in_both_output_dirs(tmp_path):
    root, variant = _REAL_SKY130_VARIANT
    (tmp_path / ".git").mkdir()
    (tmp_path / "adder.v").write_text(
        "module adder(input [3:0] a,b, output [4:0] y); assign y=a+b; endmodule\n"
    )
    script = tmp_path / "+custom map.abc"
    script.write_text("strash\nmap\n")
    path = tmp_path / "request.json"
    request = _base_request(
        sources=["adder.v"], hdl_toplevel="adder", synthesis={"abc_script": script.name}
    )

    def run(out):
        path.write_text(json.dumps({**request, "outputs": {"dir": out}}))
        return synthesize.run_synthesize(
            str(path), pdk_root=root, pdk_variant=variant, verify_equivalence=True
        )

    control = run("control")
    assert _synth_item_1(tmp_path, control)["status"] == "met"
    # Earlier builds could prove functional equivalence on a LUT-only netlist.
    saved = {**control, "instance_counts_by_type": {"$lut": 17}}
    assert _synth_item_1(tmp_path, saved)["status"] == "unmet"
    counts = control["instance_counts_by_type"]
    assert counts and all(cell.startswith("sky130_fd_sc_hd__") for cell in counts)
    assert run("+artifacts")["instance_counts_by_type"] == counts
    script.write_text("strash\n")
    with pytest.raises(synthesize.SynthesizeError, match=r"abc_script.*\$lut"):
        run("unmapped")


def test_custom_mapping_keeps_macro_and_latch_grading(tmp_path, monkeypatch):
    path = Path(
        _macro_success_env(tmp_path, monkeypatch, macros=[{"lef": "sram_8x8.lef"}])
    )
    (tmp_path / "map.abc").write_text("strash\nmap\n")
    counts = {"sram_8x8": 1, "$_DLATCH_P_": 1, "sky130_fd_sc_hd__and2_1": 2}
    _stub_yosys_success(
        monkeypatch, module_stats={"num_cells": 4, "num_cells_by_type": counts}
    )
    request = json.loads(path.read_text())
    request["synthesis"] = {"abc_script": "map.abc"}
    for expected, status in [(0, "unmet"), (1, "met")]:
        request["structural"] = {"expected_latches": expected}
        path.write_text(json.dumps(request))
        report = synthesize.run_synthesize(str(path))
        assert report["structural"]["latches"] == 1
        assert report["macro_instance_counts_by_type"] == {"sram_8x8": 1}
        assert _synth_item_1(tmp_path, report)["status"] == status
    counts["$_AND_"] = 1
    with pytest.raises(synthesize.SynthesizeError, match=r"abc_script.*\$_AND_"):
        synthesize.run_synthesize(str(path))


@pytest.mark.skipif(
    not HAVE_YOSYS or _REAL_SKY130_VARIANT is None,
    reason="requires real Yosys and Sky130 HD liberty",
)
def test_integration_real_yosys_fast_unrolled_divider(tmp_path):
    root, variant = _REAL_SKY130_VARIANT
    rtl = tmp_path / "divider.v"
    rtl.write_text("""module divider(input [31:0] numerator, denominator,
               output reg [31:0] quotient);
  integer i;
  reg [32:0] remainder;
  always @* begin
    remainder = 0;
    quotient = 0;
    for (i = 31; i >= 0; i = i - 1) begin
      remainder = (remainder << 1) | numerator[i];
      if (remainder >= {1'b0,denominator}) begin
        remainder = remainder - {1'b0,denominator};
        quotient[i] = 1'b1;
      end
    end
  end
endmodule
""")
    request = tmp_path / "request.json"
    request.write_text(
        json.dumps(
            _base_request(
                sources=[rtl.name], hdl_toplevel="divider", synthesis={"abc_fast": True}
            )
        )
    )
    report = synthesize.run_synthesize(str(request), pdk_root=root, pdk_variant=variant)
    assert report["status"] == "ok"
    assert report["structural"]["has_critical"] is False
    assert report["instance_count"] > 100
    assert all(
        cell.startswith("sky130_fd_sc_hd__")
        for cell in report["instance_counts_by_type"]
    )
    assert report["netlist_sha256"]


@pytest.fixture
def gf180_fast(tmp_path):
    if not HAVE_YOSYS:
        pytest.skip("requires Yosys")
    library, corner = "gf180mcu_fd_sc_mcu7t5v0", "tt_025C_5v00"
    variant = "gf180mcuD"
    try:
        root = pdk.find_pdk(variant=variant)["root"]
    except pdk.PdkNotFoundError:
        pytest.skip(f"requires {variant}")
    liberty = Path(
        root, variant, "libs.ref", library, "lib", f"{library}__{corner}.lib"
    )
    if not liberty.is_file():
        pytest.skip(f"requires {library} at {corner}")

    def run(top, source, *, checkout=tmp_path, verify=False, **options):
        path = checkout / "request.json"
        path.write_text(
            json.dumps(
                _base_request(
                    sources=[source],
                    hdl_toplevel=top,
                    pdk={"cell_library": library, "corner": corner},
                    constraints={"clock_period_ns": 40.0},
                    synthesis={"abc_fast": True, **options},
                )
            )
        )
        return synthesize.run_synthesize(
            str(path), pdk_root=root, pdk_variant=variant, verify_equivalence=verify
        )

    return run


def test_fast_gf180_signed_divider(tmp_path, gf180_fast):
    """On Yosys 0.67, map leaves a dangling node and buffer fails (#12647)."""
    (tmp_path / "divider.v").write_text(
        "module divider(input signed [7:0] a,b, output signed [15:0] y);\n"
        "  assign y = a / b;\nendmodule\n"
    )
    report = gf180_fast("divider", "divider.v")
    counts = report["instance_counts_by_type"]
    assert counts and all(
        cell.startswith("gf180mcu_fd_sc_mcu7t5v0__") for cell in counts
    )
    assert report["timing"]["delay_target_ps"] == 40000
    assert report["timing"]["critical_path_ps"] > 0


@pytest.mark.skipif(not shutil.which("iverilog"), reason="requires Icarus Verilog")
@pytest.mark.parametrize("options", [{}, {"abc_timeout_s": 60}])
@pytest.mark.parametrize("checkout", ["chip", "chip project"])
def test_fast_capture_preserves_readmemh_cwd(
    tmp_path, monkeypatch, gf180_fast, options, checkout
):
    """Yosys falls back to rtl/data.hex if the cwd hides the repo's ROM. It
    also splits an unquoted path at the space in the checkout's name."""
    tmp_path /= checkout
    (tmp_path / ".git").mkdir(parents=True)
    (tmp_path / "rtl").mkdir()
    (tmp_path / "data.hex").write_text("11 2a dd 31 40 15 be cb\n")
    (tmp_path / "rtl/data.hex").write_text("a0 52 34 5a 70 7b 8f 13\n")
    (tmp_path / "rtl/rom.v").write_text(
        "module rom(input [2:0] addr, output [7:0] y);\n"
        "  reg [7:0] mem [0:7];\n"
        '  initial $readmemh("data.hex", mem);\n'
        "  assign y = mem[addr];\nendmodule\n"
    )
    monkeypatch.chdir(tmp_path)
    # Exercise WASI capture even on native CI, keeping both Yosys passes real.
    monkeypatch.setattr(synthesize_abc_timing, "yosys_loses_abc_stdout", lambda: True)
    report = gf180_fast("rom", "rtl/rom.v", checkout=tmp_path, verify=True, **options)
    assert report["timing"]["critical_path_ps"] > 0
    assert report["equivalence"]["status"] == "equivalent"
    run_dir = (tmp_path / report["script_path"]["path"]).parent
    assert (run_dir / "stats.txt").is_file()
    assert not (tmp_path / "stats.txt").exists()


@pytest.mark.parametrize("fast", ["native", "inline"])
def test_constrained_fast_mapping_with_delay_target(fast):
    command = synthesize_abc.liberty_command(
        "cells.lib", fast, None, constrained=True, delay_ps=400
    )
    assert command == (
        "abc -liberty cells.lib -script +strash;dretime;retime,-o,-D,400;"
        "map,-D,400;cleanup;buffer;upsize,-D,400;dnsize,-D,400;stime,-p"
    )


@pytest.mark.parametrize("restructured", [False, True], ids=["original", "resized"])
def test_equivalence_rerun_compares_verdict_and_ignores_duration(restructured):
    from klayout_tools.evidence_canonicalize import rerun_result_for

    proof = {"status": "equivalent", "elapsed_s": 0.1}
    old = {"equivalence": dict(proof), "restructuring": {"equivalence": dict(proof)}}
    fresh = deepcopy(old)
    changed = (fresh["restructuring"] if restructured else fresh)["equivalence"]
    changed["elapsed_s"] = 0.5
    assert (
        rerun_result_for("synthesize", "report", committed=old, fresh=fresh)["status"]
        == "match"
    )
    changed["status"] = "counterexample"
    assert (
        rerun_result_for("synthesize", "report", committed=old, fresh=fresh)["status"]
        == "drifted"
    )


@pytest.mark.parametrize(
    "recorded",
    [
        None,
        [],
        {"abc_fast": 1},
        {"abc_fast": False, "abc_script": {}},
        {"abc_fast": True, "abc_script": None},
    ],
)
def test_malformed_or_fast_committed_effort_never_matches_default(recorded):
    assert synthesize_abc.mapping_check({"synthesis": recorded}, None)["match"] is False


def test_custom_mapping_requires_final_cell_counts(tmp_path):
    stats = tmp_path / "stats.json"
    stats.write_text(json.dumps({"design": {"num_cells": 1, "area": 0.0}}))
    with pytest.raises(
        synthesize.SynthesizeError, match="abc_script: missing cell counts"
    ):
        synthesize._read_stats(str(stats), "adder", abc_script_path="map.abc")


def test_custom_script_read_and_stage_errors(tmp_path, monkeypatch):
    source = tmp_path / "source.abc"
    source.write_bytes(b"map")
    mapping = synthesize_abc.resolve_mapping(
        {"synthesis": {"abc_script": source.name}},
        str(tmp_path / "request.json"),
        synthesize.SynthesizeError,
    )
    with pytest.raises(synthesize.SynthesizeError, match="could not stage"):
        mapping.stage_script(str(tmp_path / "missing"), synthesize.SynthesizeError)

    def refused(path):
        raise PermissionError("read denied")

    monkeypatch.setattr(Path, "read_bytes", refused)
    with pytest.raises(synthesize.SynthesizeError, match="could not read"):
        synthesize_abc.resolve_mapping(
            {"synthesis": {"abc_script": source.name}},
            str(tmp_path / "request.json"),
            synthesize.SynthesizeError,
        )


@pytest.mark.parametrize(
    ("fast", "expected"),
    [
        ("native", "abc -fast -liberty cells.lib"),
        ("inline", "abc -liberty cells.lib -script +strash;dretime;map"),
    ],
)
def test_fast_without_constraints_has_no_sizing(fast, expected):
    assert (
        synthesize_abc.liberty_command(
            "cells.lib", fast, None, constrained=False, delay_ps=None
        )
        == expected
    )
