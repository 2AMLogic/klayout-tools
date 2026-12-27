"""Opt-in electrical repair of a mapped netlist before placement (#9772)."""

import hashlib
import json
import os
import re
import shutil
from collections import Counter
from pathlib import Path

import pytest

from klayout_tools import _openroad_engine, synthesize
from klayout_tools import synthesize_preplacement as preplacement
from test_synthesize import _setup_success_env, _stub_yosys_success


def _request(tmp_path, **fields):
    path = tmp_path / "request.json"
    path.write_text(
        json.dumps({"sources": ["top.v"], "hdl_toplevel": "top", "pdk": {}, **fields})
    )
    return str(path)


@pytest.mark.parametrize(
    "config",
    [
        {"enabled": True},
        {"enabled": False},
        {"enabled": True, "max_fanout": 16},
        {"enabled": True, "structural_fallback": True},
    ],
)
def test_valid_request(tmp_path, config):
    assert (
        synthesize.load_request(_request(tmp_path, preplacement_repair=config))[
            "preplacement_repair"
        ]
        == config
    )


@pytest.mark.parametrize(
    ("config", "message"),
    [
        (None, "must be an object"),
        ({}, "enabled"),
        ({"enabled": 1}, "boolean"),
        ({"enabled": False, "max_fanout": False}, "positive integer"),
        ({"enabled": True, "max_fanout": 0}, "positive integer"),
        ({"enabled": True, "max_fanout": 1.5}, "positive integer"),
        ({"enabled": True, "max_fanout": None}, "positive integer"),
        ({"enabled": True, "max_sinks": 16}, "preplacement_repair.max_sinks"),
        ({"enabled": True, "structural_fallback": 1}, "fallback must be a boolean"),
    ],
)
def test_invalid_request_without_openroad(tmp_path, config, message):
    with pytest.raises(synthesize.SynthesizeError, match=message):
        synthesize.load_request(_request(tmp_path, preplacement_repair=config))


def test_disabled_matches_omitted_without_lef_or_openroad(tmp_path, monkeypatch):
    path = Path(_setup_success_env(tmp_path, monkeypatch))
    _stub_yosys_success(monkeypatch)
    original = synthesize.run_synthesize(str(path))
    path.write_text(
        json.dumps(
            {**json.loads(path.read_text()), "preplacement_repair": {"enabled": False}}
        )
    )
    disabled = synthesize.run_synthesize(str(path))
    assert (
        "preplacement_repair" not in original and "preplacement_repair" not in disabled
    )
    assert synthesize._canonicalize_synthesize_report_for_rerun_diff(
        original
    ) == synthesize._canonicalize_synthesize_report_for_rerun_diff(disabled)
    assert not list(tmp_path.rglob("preplacement_*.tcl"))


@pytest.mark.parametrize("remaining", ["u_en/X", "gain12/X", None])
def test_synthesis_requires_clean_reload(tmp_path, monkeypatch, remaining):
    path = Path(_setup_success_env(tmp_path, monkeypatch))
    _stub_yosys_success(monkeypatch)
    monkeypatch.setattr(
        preplacement, "_resolve_lef", lambda *args: (str(path), str(path))
    )
    request = json.loads(path.read_text())
    request.update(
        preplacement_repair={"enabled": True, "max_fanout": 16},
        constraints={"clock_period_ns": 4},
    )
    path.write_text(json.dumps(request))
    scripts = []

    def run(script_path, metrics_path, **kwargs):
        script = Path(script_path)
        scripts.append(script.read_text())
        report = script.with_suffix(".rpt")
        if script.stem == "preplacement_repair":
            report.write_text("u_en/X 0.15 0.8 -0.65 (VIOLATED)\n")
            (script.parent / "gcd_preplacement.pending.v").write_text(
                "module gcd(); endmodule\n"
            )
        elif remaining:
            report.write_text(f"{remaining} 0.15 0.4 -0.25 (VIOLATED)\n")
        return _openroad_engine.OpenRoadResult(0, "Resized 1", "", {})

    monkeypatch.setattr(_openroad_engine, "run_openroad", run)
    with pytest.raises(
        synthesize.SynthesizeError,
        match=remaining or "could not read preplacement reload",
    ):
        synthesize.run_synthesize(str(path))
    repair, reload = scripts
    assert repair.index("set_max_fanout 16") < repair.index(
        "repair_design -pre_placement"
    )
    for script in scripts:
        assert "report_check_types -max_capacitance -max_slew -violators" in script
        assert "create_clock" not in script and "estimate_parasitics" not in script
    assert "repair_design" not in reload
    assert not list(tmp_path.rglob("gcd_preplacement.v"))


def _fixture_netlist(sinks):
    """The four banks on en and the independent eight loads on en_lo from #9741."""
    width = sinks // 4
    lines = []
    for size in sorted({width, 8}):
        bus = f"[{size - 1}:0]"
        lines.append(
            f"module bank{size}(input clk, en, input {bus} d, output {bus} q);"
        )
        lines.extend(
            f"sky130_fd_sc_hd__edfxtp_1 ff_{i} (.CLK(clk), .DE(en), "
            f".D(d[{i}]), .Q(q[{i}]));"
            for i in range(size)
        )
        lines.append("endmodule")
    bus = f"[{sinks - 1}:0]"
    lines.extend(
        [
            f"module top(input clk, a, b, c, input {bus} d, output {bus} q, "
            "input [7:0] dc, output [7:0] qc);",
            "wire en, en_lo;",
            "sky130_fd_sc_hd__and2_1 u_en (.A(a), .B(b), .X(en));",
            "sky130_fd_sc_hd__and2_1 u_en_lo (.A(b), .B(c), .X(en_lo));",
        ]
    )
    for bank in range(4):
        bits = f"[{(bank + 1) * width - 1}:{bank * width}]"
        lines.append(
            f"bank{width} u_bank{bank} (.clk(clk), .en(en), .d(d{bits}), .q(q{bits}));"
        )
    lines.extend(["bank8 u_ctrl (.clk(clk), .en(en_lo), .d(dc), .q(qc));", "endmodule"])
    return "\n".join(lines) + "\n"


@pytest.fixture
def sky130_views():
    if os.environ.get("KLT_SKIP_OPENROAD_TESTS") == "1" or not shutil.which("openroad"):
        pytest.skip("requires OpenROAD")
    library = "sky130_fd_sc_hd"
    try:
        liberty, _, pdk = synthesize._resolve_liberty(
            library, "tt_025C_1v80", variant="sky130A"
        )
        lefs = preplacement.repair_lefs({"enabled": True}, library, pdk)
    except synthesize.SynthesizeError as exc:
        pytest.skip(f"requires the Sky130 HD fixture PDK: {exc}")
    return liberty, lefs


def _repair(directory, views, sinks, dont_use=()):
    """Run the stage on the fixture mapped into ``directory``; return its record."""
    liberty, lefs = views
    mapped = directory / "top_synth.v"
    mapped.write_text(_fixture_netlist(sinks))
    return preplacement.repair_fields(
        {"enabled": True, "max_fanout": 4 if sinks == 8 else 16},
        netlist_path=str(mapped),
        hdl_toplevel="top",
        liberty_path=liberty,
        lefs=lefs,
        clocks=[{"port": "clk", "period_ns": 10.0}],
        macros=[],
        macro_inputs=[],
        dont_use=dont_use,
        repo_root=str(directory),
    )["preplacement_repair"]


@pytest.mark.parametrize("sinks", [8, 256])
def test_scoped_repair_on_mapped_fixture(tmp_path, sky130_views, sinks):
    mapped = tmp_path / "top_synth.v"
    mapped.write_text(_fixture_netlist(sinks))
    digest = hashlib.sha256(mapped.read_bytes()).digest()
    stage = _repair(tmp_path, sky130_views, sinks)
    assert hashlib.sha256(mapped.read_bytes()).digest() == digest
    repaired = tmp_path / "top_preplacement.v"
    before = (tmp_path / "preplacement_repair.rpt").read_text()
    if sinks == 8:
        assert stage["status"] == "skipped" and stage["repaired_netlist_path"] is None
        assert "verification" not in stage  # nothing was repaired to verify
        assert "(VIOLATED)" not in before
        assert (
            not repaired.exists()
            and not (tmp_path / "preplacement_reload.tcl").exists()
        )
        return
    assert stage["status"] == "repaired" and stage["reload_violations"] == 0
    assert stage["repaired_netlist_path"] == {"path": repaired.name, "scope": "repo"}
    assert "(VIOLATED)" in before
    assert "(VIOLATED)" not in (tmp_path / "preplacement_reload.rpt").read_text()
    for name in ("repair", "reload"):
        assert (
            "create_clock -name clk -period 10.0"
            in (tmp_path / f"preplacement_{name}.tcl").read_text()
        )
    flat = repaired.read_text()
    assert len(re.findall(r"(?m)^\s*module ", flat)) == 1
    assert "sky130_fd_sc_hd__buf_" in flat
    assert re.search(
        r"sky130_fd_sc_hd__and2_1 u_en_lo\s*\(\.A\(b\),\s*\.B\(c\),\s*\.X\(en_lo\)\)",
        flat,
    )
    controls = re.findall(
        r"sky130_fd_sc_hd__edfxtp_1\s+\\u_ctrl/ff_(\d+)\s+\([^;]*?\.DE\(en_lo\)", flat
    )
    assert sorted(controls) == list("01234567")
    assert flat.count("(en_lo)") == 9  # driver plus those eight DE pins


# One buffer the resizer inserts and one driver it resizes when unrestricted.
_RESIZER_CHOICES = ("sky130_fd_sc_hd__buf_12", "sky130_fd_sc_hd__and2_4")


def _instance_counts(netlist):
    """Instance count per cell type, from the declarations OpenROAD wrote."""
    return Counter(
        re.findall(r"(?m)^\s*(sky130_fd_sc_hd__\w+)\s+\S+\s*\(", netlist.read_text())
    )


def test_repair_never_picks_an_excluded_cell(tmp_path, sky130_views):
    """The resizer honors the request's exclusions for insertion and sizing (#9775)."""
    free, held = tmp_path / "free", tmp_path / "held"
    free.mkdir()
    held.mkdir()
    _repair(free, sky130_views, 256)
    unrestricted = _instance_counts(free / "top_preplacement.v")
    # Without the exclusions the fixture exercises both choices; otherwise the
    # assertions below could pass without testing anything.
    assert all(unrestricted[cell] for cell in _RESIZER_CHOICES)

    # The built-in sky130 table plus the request's own patterns, as the stage
    # receives them from `cell_exclusions.effective`.
    excluded = (
        "sky130_fd_sc_hd__lpflow_*",
        "sky130_fd_sc_hd__probe*",
        *_RESIZER_CHOICES,
    )
    stage = _repair(held, sky130_views, 256, dont_use=excluded)
    assert stage["status"] == "repaired" and stage["reload_violations"] == 0
    restricted = _instance_counts(held / "top_preplacement.v")
    assert restricted and not any(restricted[cell] for cell in _RESIZER_CHOICES)
    repair = (held / "preplacement_repair.tcl").read_text()
    for glob in excluded:
        assert f"set_dont_use {{{glob}}}" in repair
    assert repair.rindex("set_dont_use") < repair.index("repair_design -pre_placement")


@pytest.mark.parametrize("excluded", [(), ("sky130_fd_sc_hd__buf_12",)])
def test_stubbed_repair_script_carries_the_exclusions(tmp_path, monkeypatch, excluded):
    """The request's exclusions reach the repair session, ahead of the repair."""
    path = Path(_setup_success_env(tmp_path, monkeypatch))
    _stub_yosys_success(monkeypatch)
    monkeypatch.setattr(
        preplacement, "_resolve_lef", lambda *args: (str(path), str(path))
    )
    monkeypatch.setattr(synthesize, "_abc_supports_dont_use", lambda: True)
    request = json.loads(path.read_text())
    request.update(
        preplacement_repair={"enabled": True},
        constraints={"clock_period_ns": 4, "dont_use": list(excluded)},
    )
    path.write_text(json.dumps(request))
    scripts = {}

    def run(script_path, metrics_path, **kwargs):
        script = Path(script_path)
        scripts[script.stem] = script.read_text()
        script.with_suffix(".rpt").write_text("")
        return _openroad_engine.OpenRoadResult(0, "", "", {})

    monkeypatch.setattr(_openroad_engine, "run_openroad", run)
    report = synthesize.run_synthesize(str(path))
    assert report["preplacement_repair"]["status"] == "skipped"
    assert set(excluded) <= set(report["cell_exclusions"]["effective"])
    repair = scripts["preplacement_repair"]
    assert repair.count("set_dont_use") == len(report["cell_exclusions"]["effective"])
    for glob in report["cell_exclusions"]["effective"]:
        assert repair.index(f"set_dont_use {{{glob}}}") < repair.index(
            "repair_design -pre_placement"
        )
