"""``request.synthesis.flatten``: flatten the elaborated design before mapping,
so ABC can optimize across module boundaries (#11986).
"""

import json
from pathlib import Path

import pytest

from klayout_tools import synthesize, synthesize_abc, synthesize_arithmetic
from klayout_tools.cli import main
from test_synthesize import (
    _REAL_SKY130_VARIANT,
    HAVE_YOSYS,
    _base_request,
    _setup_success_env,
    _stub_yosys_success,
)
from test_synthesize_abc_stages import intercept_stage
from test_synthesize_preserve_state import (
    _BANK,
    _DESIGN,
    _TARGETS,
    _state_bits,
    _synthesize,
)

pytestmark = pytest.mark.usefixtures("real_build_identity_git")

_FLATTEN_COMMANDS = ("flatten", "flatten -noscopeinfo")

# Two logic-bearing leaves, one of which owns a memory and all the movable `reg`
# declarations, plus a `keep_hierarchy` module with a child of its own.
_HIERARCHY_RTL = """module leaf_add(input clk, input [7:0] a, input [7:0] b,
                output reg [7:0] q);
  always @(posedge clk) q <= a + b;
endmodule
module leaf_mem(input clk, input we, input [1:0] addr, input [7:0] a,
                output [7:0] q);
  reg [7:0] mem [0:3];
  reg [7:0] r0;
  reg [7:0] r1;
  always @(posedge clk) begin
    if (we) mem[addr] <= a;
    r0 <= mem[addr] ^ a;
    r1 <= r0 + a;
  end
  assign q = r1 & r0;
endmodule
module inner(input [7:0] a, output [7:0] y);
  assign y = ~a;
endmodule
(* keep_hierarchy *)
module kept(input [7:0] a, output [7:0] y);
  inner u_i(.a(a), .y(y));
endmodule
module top(input clk, input we, input [1:0] addr, input [7:0] a,
           input [7:0] b, output [7:0] y, output [7:0] z);
  wire [7:0] x;
  leaf_add u_a(.clk(clk), .a(a), .b(b), .q(x));
  leaf_mem u_m(.clk(clk), .we(we), .addr(addr), .a(x), .q(y));
  kept u_k(.a(y), .y(z));
endmodule
"""


def _setup(tmp_path, monkeypatch, **fields) -> Path:
    monkeypatch.delenv("KLT_YOSYS_TIMEOUT_S", raising=False)
    (tmp_path / ".git").mkdir(exist_ok=True)
    path = Path(_setup_success_env(tmp_path, monkeypatch))
    path.write_text(json.dumps({**json.loads(path.read_text()), **fields}))
    _stub_yosys_success(monkeypatch)
    monkeypatch.setattr(synthesize_abc, "_probe_yosys", lambda _: "    -noscopeinfo\n")
    return path


def _scripts(tmp_path: Path, report: dict) -> dict[str, list[str]]:
    """Every ``.ys`` the run wrote, trial directories included, keyed by the
    run-relative name, with the run directory's own name removed."""
    run_dir = (tmp_path / report["netlist_path"]["path"]).parent
    return {
        str(path.relative_to(run_dir)): path.read_text()
        .replace(run_dir.name, "RUN")
        .splitlines()
        for path in sorted(run_dir.rglob("*.ys"))
    }


def _without_flatten(lines: list[str]) -> list[str]:
    return [
        line
        for line in lines
        if line not in _FLATTEN_COMMANDS and "_hierarchy_stats.json " not in line
    ]


def _assert_flattens_before_mapping(name: str, lines: list[str]) -> None:
    """``name`` flattens once before its first ``synth`` or ``abc`` line."""
    (at,) = [i for i, line in enumerate(lines) if line in _FLATTEN_COMMANDS]
    mapping = [i for i, line in enumerate(lines) if line.startswith(("synth ", "abc"))]
    assert mapping and at < min(mapping), name


@pytest.mark.parametrize("value", [1, "true", None])
def test_option_must_be_a_boolean(tmp_path, capsys, value):
    path = tmp_path / "request.json"
    path.write_text(json.dumps(_base_request(synthesis={"flatten": value})))
    assert main(["synthesize", str(path), "--format", "json"]) == 1
    message = json.loads(capsys.readouterr().err)["error"]["message"]
    assert "request.synthesis.flatten must be a boolean" in message


@pytest.mark.parametrize(
    "mapping",
    [{}, {"abc_fast": True}, {"abc_script": "map.abc"}, {"abc_timeout_s": 5}],
    ids=["default", "abc_fast", "abc_script", "staged"],
)
def test_option_adds_only_the_flatten_passes(tmp_path, monkeypatch, mapping):
    path = _setup(tmp_path, monkeypatch)
    (tmp_path / "map.abc").write_text("strash\nmap\n")
    monkeypatch.setattr(synthesize, "_abc_supports_option", lambda _: True)
    if "abc_timeout_s" in mapping:
        intercept_stage(monkeypatch, fail_stage=None)
    request = json.loads(path.read_text())
    reports, scripts = {}, {}
    for name, extra in (("off", {}), ("on", {"flatten": True})):
        path.write_text(json.dumps({**request, "synthesis": {**mapping, **extra}}))
        reports[name] = synthesize.run_synthesize(str(path))
        scripts[name] = _scripts(tmp_path, reports[name])

    assert "flatten" not in reports["off"]["synthesis"]
    assert reports["on"]["synthesis"]["flatten"] is True
    # Omitted and `false` are the same request.
    path.write_text(json.dumps({**request, "synthesis": {**mapping, "flatten": False}}))
    explicit = synthesize.run_synthesize(str(path))
    assert explicit["synthesis"] == reports["off"]["synthesis"]
    assert _scripts(tmp_path, explicit) == scripts["off"]

    mapping_script = (
        "synth_gcd.pre_abc.ys" if "abc_timeout_s" in mapping else "synth_gcd.ys"
    )
    for name in (mapping_script, "gcd_memory_evidence.ys"):
        _assert_flattens_before_mapping(name, scripts["on"][name])
    assert {
        name: _without_flatten(lines) for name, lines in scripts["on"].items()
    } == scripts["off"]


@pytest.mark.parametrize(
    ("help_text", "expected"),
    [
        ("    -wb\n", "flatten"),
        ("    -noscopeinfo\n", "flatten -noscopeinfo"),
        ("", "flatten -noscopeinfo"),
    ],
    ids=["legacy", "modern", "probe_failed"],
)
def test_selects_flatten_command_once_per_enabled_run(
    tmp_path, monkeypatch, help_text, expected
):
    path = _setup(tmp_path, monkeypatch)
    probes = []

    def probe(args):
        probes.append(args)
        return help_text

    monkeypatch.setattr(synthesize_abc, "_probe_yosys", probe)
    synthesize.run_synthesize(str(path))
    assert probes == []
    request = json.loads(path.read_text())
    path.write_text(json.dumps({**request, "synthesis": {"flatten": True}}))
    scripts = _scripts(tmp_path, synthesize.run_synthesize(str(path)))
    assert probes == [["-p", "help flatten"]]
    for name in ("synth_gcd.ys", "gcd_memory_evidence.ys"):
        assert [line for line in scripts[name] if line.startswith("flatten")] == [
            expected
        ]


def test_arithmetic_and_order_trials_flatten_too(tmp_path, monkeypatch):
    path = _setup(
        tmp_path,
        monkeypatch,
        synthesis={"flatten": True},
        arithmetic={"adders": "auto", "candidates": ["ripple"], "verify_adders": False},
    )
    monkeypatch.setattr(synthesize_arithmetic, "_probe_add_widths", lambda **kw: [16])
    report = synthesize.run_synthesize(str(path), order_sensitivity=2)

    scripts = _scripts(tmp_path, report)
    mapping_scripts = [n for n in scripts if Path(n).name == "synth_gcd.ys"]
    # The production script, at least one adder trial and one order variant.
    assert len({Path(n).parent for n in mapping_scripts}) >= 3, sorted(scripts)
    assert any("variant_" in name for name in mapping_scripts), sorted(scripts)
    for name in mapping_scripts:
        _assert_flattens_before_mapping(name, scripts[name])


@pytest.mark.parametrize("recorded", [True, False], ids=["flat", "hierarchical"])
def test_check_compares_the_option(tmp_path, monkeypatch, recorded):
    path = _setup(tmp_path, monkeypatch, synthesis={"flatten": recorded})
    report = synthesize.run_synthesize(str(path))
    committed = tmp_path / "committed.json"
    committed.write_text(json.dumps(report))
    check = synthesize.check_synthesize_report(str(committed), str(path))
    assert check["status"] == "match"

    request = json.loads(path.read_text())
    request["synthesis"] = {"flatten": not recorded}
    path.write_text(json.dumps(request))
    check = synthesize.check_synthesize_report(str(committed), str(path))
    assert [c["field"] for c in check["checks"] if not c["match"]] == ["synthesis"]


def test_a_non_boolean_committed_value_never_matches():
    recorded = {**synthesize_abc.DEFAULT_MAPPING.report(), "flatten": 1}
    assert synthesize_abc.mapping_check({"synthesis": recorded}, None)["match"] is False


@pytest.mark.skipif(
    not HAVE_YOSYS or _REAL_SKY130_VARIANT is None,
    reason="requires Yosys and Sky130 HD liberty",
)
@pytest.mark.parametrize(
    "mapping", [{}, {"abc_timeout_s": 60}], ids=["single", "staged"]
)
def test_real_synthesis_flattens_all_but_keep_hierarchy(tmp_path, mapping):
    root, variant = _REAL_SKY130_VARIANT
    (tmp_path / ".git").mkdir()
    (tmp_path / "top.v").write_text(_HIERARCHY_RTL)
    reports = {}
    for name, flatten in (("hierarchical", False), ("flat", True)):
        path = tmp_path / f"{name}.json"
        path.write_text(
            json.dumps(
                _base_request(
                    sources=["top.v"],
                    hdl_toplevel="top",
                    synthesis={**mapping, "flatten": flatten},
                )
            )
        )
        reports[name] = synthesize.run_synthesize(
            str(path),
            pdk_root=root,
            pdk_variant=variant,
            order_sensitivity=1 if flatten else None,
        )

    def rows(report):
        return {row["module"] for row in report["modules"]}

    def netlist(report):
        return (tmp_path / report["netlist_path"]["path"]).read_text()

    def memory(report):
        mapped = report["memory_mapping"]
        return mapped["status"], [row["module"] for row in mapped["modules"]]

    hierarchical, flat = reports["hierarchical"], reports["flat"]
    assert rows(hierarchical) == {"top", "leaf_add", "leaf_mem", "kept", "inner"}
    assert memory(hierarchical) == ("lowered_to_logic", ["leaf_mem"])
    for leaf in ("leaf_add", "leaf_mem"):
        assert f"\n  {leaf} u_" in netlist(hierarchical)
        assert f"{leaf} " not in netlist(flat)

    # `kept` stays a module of its own; its unmarked child folds into it.
    assert rows(flat) == {"top", "kept"}
    assert "\n  kept u_k " in netlist(flat)
    # The child's memory is now the top's, and no stage disagrees about it.
    assert memory(flat) == ("lowered_to_logic", ["top"])
    # No `$scopeinfo` bookkeeping cell is counted as a cell.
    for cell in flat["instance_counts_by_type"]:
        assert cell.startswith("sky130_fd_sc_hd__"), cell
    assert sum(flat["instance_counts_by_type"].values()) == flat["instance_count"]
    # `--order-sensitivity` still permutes the flattened child's declarations.
    sensitivity = flat["sensitivity"]
    assert sensitivity["status"] == "ok", sensitivity
    assert sensitivity["movable_declarations"] == 3  # `mem`, `r0`, `r1`
    assert sensitivity["modules_not_permuted"] == []


@pytest.mark.skipif(not HAVE_YOSYS, reason="requires Yosys")
def test_real_generic_target_flattens(tmp_path):
    """The generic target (#12001) reads no liberty and flattens the same way."""
    (tmp_path / ".git").mkdir()
    (tmp_path / "top.v").write_text(_HIERARCHY_RTL)
    path = tmp_path / "request.json"
    request = _base_request(
        sources=["top.v"],
        hdl_toplevel="top",
        pdk={"cell_library": "generic"},
        synthesis={"flatten": True},
    )
    path.write_text(json.dumps(request))
    report = synthesize.run_synthesize(str(path), order_sensitivity=1)

    assert report["synthesis"]["flatten"] is True
    assert {row["module"] for row in report["modules"]} == {"top", "kept"}
    assert report["target"]["cells_outside_gate_set"] == []
    assert "$scopeinfo" not in report["instance_counts_by_type"]
    mapped = report["memory_mapping"]
    assert [row["module"] for row in mapped["modules"]] == ["top"]
    assert report["sensitivity"]["movable_declarations"] == 3
    scripts = _scripts(tmp_path, report)
    for name in ("synth_top.ys", "top_memory_evidence.ys"):
        _assert_flattens_before_mapping(name, scripts[name])
        assert not any("-liberty" in line for line in scripts[name]), name

    committed = tmp_path / "committed.json"
    committed.write_text(json.dumps(report))
    check = synthesize.check_synthesize_report(str(committed), str(path))
    assert check["status"] == "match", check
    path.write_text(json.dumps({**request, "synthesis": {}}))
    check = synthesize.check_synthesize_report(str(committed), str(path))
    assert [c["field"] for c in check["checks"] if not c["match"]] == ["synthesis"]


@pytest.mark.skipif(not HAVE_YOSYS, reason="requires Yosys")
def test_flatten_preserves_user_scopeinfo_instance(tmp_path):
    (tmp_path / ".git").mkdir()
    (tmp_path / "top.v").write_text(
        r"""(* keep_hierarchy *)
module \$scopeinfo (input a, output y);
  assign y = ~a;
endmodule
module wrapper(input a, output y);
  \$scopeinfo u_inv(.a(a), .y(y));
endmodule
module top(input a, output y);
  wrapper u_wrapper(.a(a), .y(y));
endmodule
"""
    )
    path = tmp_path / "request.json"
    path.write_text(
        json.dumps(
            _base_request(
                sources=["top.v"],
                hdl_toplevel="top",
                pdk={"cell_library": "generic"},
                synthesis={"flatten": True},
            )
        )
    )
    report = synthesize.run_synthesize(str(path))
    netlist = tmp_path / report["netlist_path"]["path"]
    assert r"\$scopeinfo \u_wrapper.u_inv (" in " ".join(netlist.read_text().split())
    assert report["instance_counts_by_type"] == {"$_NOT_": 1}

    # The dissolved wrapper leaves only the user's inverter instance in top,
    # including in the memory-evidence frontend's first snapshot.
    evidence = json.loads((netlist.parent / "top_memory_elaborated.json").read_text())
    assert evidence["modules"][r"\top"]["num_cells_by_type"] == {r"\$scopeinfo": 1}


@pytest.mark.parametrize("target", _TARGETS)
def test_flatten_keeps_every_register_with_preserve_state(tmp_path, target):
    """Flattening puts `top` and `bank` registers that share a `D` side by side,
    where `preserve_state` (#12093) still has to keep each one."""
    options = {"flatten": True, "preserve_state": True}
    report = _synthesize(tmp_path, _DESIGN, target, options)

    assert report["synthesis"]["flatten"] is True
    assert report["synthesis"]["preserve_state"] is True
    assert {row["module"] for row in report["modules"]} == {"top"}
    assert _state_bits(tmp_path, report, target) == {
        "top": sorted(_BANK | {"st[0]", "st[1]"} | {f"u_bank.{n}" for n in _BANK})
    }
