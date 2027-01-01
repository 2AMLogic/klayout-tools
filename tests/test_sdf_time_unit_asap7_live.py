"""Issue #8332 live: both producers' explicit SDF unit on public ASAP7.

ASAP7's Liberty is in ps and its public Verilog models are
`` `timescale 1ns/10ps ``, so the default export of either producer is
refused by ``klt functional-verification`` (#7983). This module routes the
two-inverter block of ``test_place_and_route_asap7_spef_sdf`` once with
real OpenROAD and checks, on both production paths (``klt place-and-route``
``post_route_sdf_time_unit`` and ``klt sta`` ``sdf_time_unit`` over the
routed DEF + SPEF):

- the default export is unchanged (``(TIMESCALE 1ps)``, no new fields);
- the explicit-unit export has ``(TIMESCALE 1ns)``, equals the default
  file with every value moved three decimal places -- byte for byte, both
  being separate engine runs delivered with the one fixed ``DATE`` (issue
  #12499) -- and reports the hash of the delivered bytes;
- a loaded, timed Icarus control (output loads 0.02 pF and 0.2 pF, the
  issue's measured pair, 0.080 ns and 0.790 ns there) passes only with the
  converted file: no SDF, a header-only rewrite, and the raw ps file
  (refused before the build) all fail it.

Skips, each with a reason: no ``openroad``, ``KLT_SKIP_OPENROAD_TESTS=1``,
no pinned lambdapdk ASAP7 tree (``scripts/fetch-pdks.sh``), or no Icarus.
Run single-process.
"""

from __future__ import annotations

import hashlib
import json
import re
from decimal import ROUND_HALF_UP, Decimal
from pathlib import Path

import pytest

from helpers.tool_probes import HAVE_ICARUS
from klayout_tools.functional_verification import run_functional_verification
from klayout_tools.functional_verification_base import FunctionalVerificationError
from klayout_tools.place_and_route import run_place_and_route
from klayout_tools.post_route_sta import run_sta
from klayout_tools.sdf_time_unit import convert_sdf_text
from test_place_and_route_asap7_spef_sdf import (
    _NETLIST,
    _RVT,
    _SKIP_REASON,
    _make_asap7_install,
    _request,
)

_MODELS = _RVT / "verilog/asap7sc7p5t_INVBUF_RVT_TT.v"
if not _SKIP_REASON and not _MODELS.is_file():
    _SKIP_REASON = "pinned lambdapdk ASAP7 Verilog models not found"
pytestmark = [
    pytest.mark.skipif(bool(_SKIP_REASON), reason=_SKIP_REASON),
    pytest.mark.usefixtures("real_build_identity_git"),
]
_NEEDS_ICARUS = pytest.mark.skipif(not HAVE_ICARUS, reason="iverilog/vvp not installed")

#: The issue's measured loads and edge delays (OpenROAD 26Q3-1510).
_MEASURED_NS = {"0.02": Decimal("0.080"), "0.2": Decimal("0.790")}
_FIXED_DATE = '(DATE "Thu Jan 01 00:00:00 1970")'


def _sha256(path: Path) -> str:
    return "sha256:" + hashlib.sha256(path.read_bytes()).hexdigest()


@pytest.fixture(scope="module")
def routed(tmp_path_factory):
    """One routed block per explicit unit setting, plus the PDK env."""
    root = tmp_path_factory.mktemp("asap7_unit")
    pdk_root = root / "pdkroot"
    _make_asap7_install(pdk_root, descriptor=False)
    patch = pytest.MonkeyPatch()
    patch.setenv("KLT_CACHE_DIR", str(root / "cache"))
    patch.setenv("PDK_ROOT", str(pdk_root))
    patch.setenv("PDK", "asap7A")
    reports = {}
    try:
        for unit in (None, "1ns"):
            work = root / f"pnr_{unit or 'default'}"
            work.mkdir()
            (work / "top.v").write_text(_NETLIST, encoding="utf-8")
            request = _request()
            if unit is not None:
                request["post_route_sdf_time_unit"] = unit
            (work / "request.json").write_text(json.dumps(request), encoding="utf-8")
            patch.chdir(work)
            reports[unit] = run_place_and_route(str(work / "request.json"))
        yield root, reports
    finally:
        patch.undo()


def _assert_converted(default_sdf: Path, unit_sdf: Path) -> None:
    default_text = default_sdf.read_text(encoding="utf-8")
    unit_text = unit_sdf.read_text(encoding="utf-8")
    assert "(TIMESCALE 1ps)" in default_text
    assert "(TIMESCALE 1ns)" in unit_text and "(TIMESCALE 1ps)" not in unit_text
    # Two engine runs, so two wall-clock stamps; both are delivered fixed.
    assert default_text.count(_FIXED_DATE) == unit_text.count(_FIXED_DATE) == 1
    assert default_text.count("(DATE ") == unit_text.count("(DATE ") == 1
    # Moving every value back three places restores the default file.
    back, original = convert_sdf_text(unit_text, "1ps")
    assert original == "1ns"
    assert back == default_text
    assert convert_sdf_text(default_text, "1ns")[0] == unit_text


def test_place_and_route_default_and_explicit_unit(routed):
    _, reports = routed
    default, explicit = reports[None]["spef_sta"], reports["1ns"]["spef_sta"]
    assert sorted(k for k in default if k.startswith("sdf")) == ["sdf_path"]
    sdf = Path(explicit["sdf_path"])
    assert explicit["sdf_time_unit"] == "1ns"
    assert explicit["sdf_converted_from"] == "1ps"
    assert explicit["sdf_content_hash"] == _sha256(sdf)
    _assert_converted(Path(default["sdf_path"]), sdf)


def _sta(root: Path, reports, load: str, unit: str | None) -> tuple[dict, Path]:
    out_dir = Path(reports[None]["def_path"]).parent
    work = root / f"sta_{load}_{unit or 'default'}"
    work.mkdir(exist_ok=True)  # the timed control re-runs the default export
    request = {
        "def": str(out_dir / "top.def"),
        "spef": str(out_dir / "top_route.spef"),
        "pdk": {"cell_library": "asap7sc7p5t_rvt", "corner": "TT"},
        "constraints": {
            "clock_port": "clk",
            "clock_period_ns": 1.0,
            "output_load_pf": float(load),
        },
        "sdf": True,
    }
    if unit is not None:
        request["sdf_time_unit"] = unit
    (work / "request.json").write_text(json.dumps(request), encoding="utf-8")
    report = run_sta(str(work / "request.json"))
    (sdf,) = (work / ".klt" / "sta").glob("*.sdf")
    return report, sdf


def _edge_delay_ns(sdf_text: str) -> Decimal:
    """What Icarus applies for a rising ``a`` through both inverters: each
    typ delay rounded to the models' 10 ps precision. ``u1`` falls (second
    IOPATH triple), ``u2`` rises (first); interconnects add their typ."""
    triple = r"\(([-\d.]*):([-\d.]*):([-\d.]*)\)"
    rise: dict[str, str] = {}
    fall: dict[str, str] = {}
    cell = r"\(INSTANCE (u[12])\)\s*\(DELAY\s*\(ABSOLUTE\s*"
    arcs = re.findall(rf"{cell}\(IOPATH A Y {triple} {triple}\)", sdf_text)
    for name, *values in arcs:
        rise[name], fall[name] = values[1], values[4]
    wires = re.findall(rf"\(INTERCONNECT \S+ \S+ {triple}\)", sdf_text)
    step = Decimal("0.01")
    applied = [typ for _, typ, _ in wires] + [fall["u1"], rise["u2"]]
    return sum(Decimal(typ).quantize(step, ROUND_HALF_UP) for typ in applied)


_BENCH = """\
`timescale 1ns/10ps
module tb;
  reg clk = 0;
  reg a = 0;
  wire y;
  realtime t0, dt;
  top dut(.a(a), .clk(clk), .y(y));
  initial begin
    #10;
    a = 1;
    t0 = $realtime;
    fork : wait_edge
      begin @(posedge y); disable wait_edge; end
      begin #5000; disable wait_edge; end
    join
    dt = $realtime - t0;
    $display("EDGE_DELAY_NS=%0.3f", dt);
    if (dt > {lo} && dt < {hi}) $display("PASS");
    else $display("FAIL: want {want} ns");
    $finish;
  end
endmodule
"""


def _simulate(work: Path, netlist: Path, sdf_text: str | None, want: Decimal) -> str:
    """Run the timed bench through ``klt functional-verification``; the
    transcript, or the refusal message when the preflight refuses."""
    work.mkdir()
    (work / "models.v").write_bytes(_MODELS.read_bytes())
    (work / "top.v").write_text(netlist.read_text(encoding="utf-8"), encoding="utf-8")
    half = Decimal("0.005")
    (work / "tb.v").write_text(
        _BENCH.replace("{lo}", str(want - half))
        .replace("{hi}", str(want + half))
        .replace("{want}", str(want)),
        encoding="utf-8",
    )
    testbench = {"verilog_top": "tb", "pass_marker": "PASS", "fail_marker": "FAIL"}
    request = {
        "engine": "icarus",
        "sources": ["models.v", "top.v", "tb.v"],
        "hdl_toplevel": "top",
        "testbench": testbench,
    }
    if sdf_text is not None:
        (work / "top.sdf").write_text(sdf_text, encoding="utf-8")
        testbench["dut_instance"] = "tb.dut"
        request["options"] = {"sdf": {"file": "top.sdf", "corner": "typ"}}
    (work / "request.json").write_text(json.dumps(request), encoding="utf-8")
    try:
        report = run_functional_verification(str(work / "request.json"))
    except FunctionalVerificationError as exc:
        return f"REFUSED: {exc}"
    transcript = work / ".klt" / "functional-verification" / "test_icarus.log"
    return f"{report['status']}\n{transcript.read_text(encoding='utf-8')}"


@pytest.mark.parametrize("load", sorted(_MEASURED_NS))
def test_sta_default_and_explicit_unit(routed, load, monkeypatch):
    root, reports = routed
    monkeypatch.chdir(root)  # the OpenROAD container mounts $PWD
    default_report, default_sdf = _sta(root, reports, load, None)
    unit_report, unit_sdf = _sta(root, reports, load, "1ns")
    assert set(default_report["sdf"]) == {"path", "scope", "content_hash"}
    assert unit_report["sdf"]["time_unit"] == "1ns"
    assert unit_report["sdf"]["converted_from"] == "1ps"
    assert unit_report["sdf"]["content_hash"] == _sha256(unit_sdf)
    _assert_converted(default_sdf, unit_sdf)


@_NEEDS_ICARUS
@pytest.mark.parametrize("load", sorted(_MEASURED_NS))
def test_timed_icarus_control(routed, load, record_property, monkeypatch):
    root, reports = routed
    monkeypatch.chdir(root)  # the OpenROAD container mounts $PWD
    netlist = Path(reports[None]["verilog_path"])
    _, raw_sdf = _sta(root, reports, f"{load}", None)
    raw = raw_sdf.read_text(encoding="utf-8")
    converted = convert_sdf_text(raw, "1ns")[0]
    want = _edge_delay_ns(converted)
    record_property(f"edge_delay_ns_{load}pF", str(want))
    # A nonzero delay the models' 10 ps resolution can see, near the
    # issue's measurement on the same route.
    assert want > 0
    assert abs(want - _MEASURED_NS[load]) <= Decimal("0.02"), want
    sims = root / f"sim_{load}"
    sims.mkdir()

    passed = _simulate(sims / "converted", netlist, converted, want)
    assert passed.startswith("pass\n") and "PASS" in passed, passed
    assert f"EDGE_DELAY_NS={want:.3f}" in passed

    missing = _simulate(sims / "none", netlist, None, want)
    assert "EDGE_DELAY_NS=0.000" in missing and "FAIL" in missing, missing

    header_only = raw.replace("(TIMESCALE 1ps)", "(TIMESCALE 1ns)")
    scaled = _simulate(sims / "header_only", netlist, header_only, want)
    assert "FAIL" in scaled and "EDGE_DELAY_NS=0" not in scaled, scaled

    refused = _simulate(sims / "raw", netlist, raw, want)
    assert refused.startswith("REFUSED") and "1000x too large" in refused, refused
