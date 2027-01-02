"""Live tier of ``klt sta``'s FST activity input (issue #12585).

Three chains the hermetic tests in ``test_sta_activity_fst.py`` cannot show:

- the installed Icarus re-makes the committed ``activity`` fixtures, and the
  FST and VCD of each run still agree;
- the ``trace.path`` of a real ``klt functional-verification`` run on Icarus
  with ``options.trace: true`` is read as an activity file as it is;
- the real OpenSTA session takes an Icarus FST and reports the power it
  reports for the VCD of the same run. This one joins the ``live_openroad``
  lane, which has no Icarus, so it reads a committed pair.
"""

from __future__ import annotations

import hashlib
import json
import shutil
import subprocess
from pathlib import Path

import pytest

from helpers.tool_probes import SKIP_NO_COCOTB, SKIP_NO_ICARUS
from klayout_tools._sta_activity_file import read_activity_file
from klayout_tools.post_route_sta import run_sta
from test_post_route_sta import (
    _LIVE_ONLY,
    _propagated_constraints,
    _write,
    _write_request,
)
from test_sta_activity_fst import (
    FIXTURES,
    REPO_ROOT,
    _field,
    load,
    needs_cargo,
    use_checkout_klt_wave,
)

pytestmark = pytest.mark.usefixtures("real_build_identity_git")

FUNCTIONAL_EXAMPLE = REPO_ROOT / "examples" / "functional-verification"


@pytest.fixture
def klt_wave(monkeypatch) -> str:
    return use_checkout_klt_wave(monkeypatch)


def _simulate(work: Path, source: Path, *defines: str, fst: bool) -> None:
    flags = [f"-D{name}" for name in (*defines, *(["FST"] if fst else []))]
    image = str(work / "sim.vvp")
    subprocess.run(["iverilog", *flags, "-o", image, str(source)], check=True)
    subprocess.run(
        ["vvp", "-n", image, *(["-fst"] if fst else [])],
        check=True,
        cwd=work,
        stdout=subprocess.DEVNULL,
    )


@needs_cargo
@SKIP_NO_ICARUS
@pytest.mark.parametrize("defines", [(), ("DUMPOFF",), ("DUMPOFF", "DUMPALL")])
def test_live_icarus_fst_and_vcd_of_one_run_agree(klt_wave, tmp_path, defines):
    """The committed fixtures, re-made by the installed Icarus."""
    for fst in (False, True):
        _simulate(tmp_path, FIXTURES / "activity.v", *defines, fst=fst)
    for scope in ("tb", "tb/dut"):
        vcd, _ = read_activity_file(str(tmp_path / "activity.vcd"), scope, "clk")
        fst, _ = read_activity_file(str(tmp_path / "activity.fst"), scope, "clk")
        assert fst.format == "fst"
        assert (fst.signals, fst.duration_ns) == (vcd.signals, vcd.duration_ns)
        assert fst.clock_period_ns == vcd.clock_period_ns == 10


@needs_cargo
@SKIP_NO_ICARUS
@SKIP_NO_COCOTB
def test_live_functional_verification_trace_is_an_activity_file(klt_wave, tmp_path):
    """`trace.path` of an Icarus run with `options.trace: true` goes straight
    into `power_activity_file.path`."""
    from klayout_tools.functional_verification import run_functional_verification

    for name in ("gcd.v", "test_gcd.py"):
        shutil.copy(FUNCTIONAL_EXAMPLE / name, tmp_path / name)
    request = json.loads((FUNCTIONAL_EXAMPLE / "request.json").read_text())
    request["options"]["trace"] = True
    request_path = _write_request(tmp_path / "request.json", request)

    trace = run_functional_verification(request_path)["trace"]

    assert trace["format"] == "fst"
    source = load(tmp_path, path=trace["path"], scope="gcd")
    assert source.activity.format == "fst"
    assert source.content_hash == (
        "sha256:" + hashlib.sha256(Path(trace["path"]).read_bytes()).hexdigest()
    )
    # The testbench clock: 10 ns, two toggles a period, high half the time.
    assert source.activity.clock_period_ns == 10
    rate, duty = source.activity.signals["clk"]
    assert rate == pytest.approx(0.2, rel=0.01)
    assert duty == pytest.approx(0.5, abs=0.01)
    assert {"rst_n", "start", "done", "a_in[0]", "result[0]"} <= set(
        source.activity.signals
    )


#: The netlist `klt sta` times. `activity_top.v` is its behavioural twin with
#: the same net names: `na` toggles every cycle, everything else every fourth.
_NETLIST = """\
module top (clk, a, b, q_a, q_b);
  input clk, a, b;
  output q_a, q_b;
  wire na, nb;
  sky130_fd_sc_hd__inv_4 inv_a (.A(a), .Y(na));
  sky130_fd_sc_hd__inv_4 inv_b (.A(b), .Y(nb));
  sky130_fd_sc_hd__dfxtp_1 ff_a (.CLK(clk), .D(na), .Q(q_a));
  sky130_fd_sc_hd__dfxtp_1 ff_b (.CLK(clk), .D(nb), .Q(q_b));
endmodule
"""


def _live_report(tmp_path: Path, activity_file: Path) -> dict:
    case_dir = tmp_path / activity_file.suffix[1:]
    case_dir.mkdir()
    _write(case_dir / "top.v", _NETLIST)
    shutil.copy(activity_file, case_dir / activity_file.name)
    request = {
        "verilog": "top.v",
        "hdl_toplevel": "top",
        "pdk": {"cell_library": "sky130_fd_sc_hd", "corner": "tt_025C_1v80"},
        "constraints": _propagated_constraints(**_field(activity_file.name)),
    }
    request_path = _write_request(case_dir / "request.json", request)
    return run_sta(request_path, pdk_variant="sky130A")


@needs_cargo
@_LIVE_ONLY
def test_live_engine_takes_an_icarus_fst_like_its_vcd(klt_wave, tmp_path):
    """The FST and the VCD of one Icarus run annotate the same nets and give
    the same power on the real engine."""
    fst = _live_report(tmp_path, FIXTURES / "activity_top.fst")
    vcd = _live_report(tmp_path, FIXTURES / "activity_top.vcd")

    assert fst["power_basis"]["activity_source"] == "fst"
    assert vcd["power_basis"]["activity_source"] == "vcd"
    block = fst["power_basis"]["activity_file"]
    assert block["format"] == "fst"
    # a, b, na, nb, q_a, q_b and clk; clk takes the clock definition's.
    assert block["design_nets_annotated"] == 6
    assert block["design_nets_total"] == 7
    assert block["design_nets_clock"] == 1
    assert block["file_clock_period_ns"] == 2.0
    assert block["clock_period_mismatch"] is False
    assert fst["estimated_power_mw"] == vcd["estimated_power_mw"]
    assert fst["estimated_power_mw"] > 0
