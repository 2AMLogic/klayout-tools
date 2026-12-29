"""Live (real OpenROAD + real sky130A) check of ``klt place-and-route --eco``
(issue #11364).

One small deterministic design is synthesized and routed once per module at
the typical corner; the repair is then measured at a slow corner, where the
routed netlist has max-transition violators to repair. The edit set is read
off the routed design itself (the highest-fanout internally driven signal
net, its driver and two of its loads), so a synthesis rename cannot break
the test.

The acceptance criteria this pins: a resize and a buffer insertion on a
small routed design; unedited non-filler instances that legalization did not
need to move keep their locations; the before/after violator counts with
their parasitic basis; the nets outside the edit set whose guides changed;
the route DRC and unrouted counts; an unknown name in an edit is a non-zero
exit naming the entry; the inputs keep their bytes; and the repaired DEF is
accepted by ``klt sta`` and by ``klt place-and-route --from-def``.

Gated like ``test_place_and_route.py``'s other real-toolchain tests (skipped,
never failed, without both halves of the toolchain).
"""

from __future__ import annotations

import hashlib
import json
import os
import re
from pathlib import Path

import pytest

from klayout_tools.cli import main
from klayout_tools.place_and_route import run_place_and_route
from klayout_tools.place_and_route_base import PlaceAndRouteError
from klayout_tools.place_and_route_eco import run_eco
from klayout_tools.post_route_sta import run_sta
from klayout_tools.synthesize import run_synthesize
from test_place_and_route import (
    _REAL_SKY130_PNR_VARIANT,
    _base_request,
    _synth_netlist_path,
    _write_request,
)
from test_place_and_route import HAVE_OPENROAD as _HAVE_OPENROAD

pytestmark = [
    pytest.mark.skipif(
        not _HAVE_OPENROAD, reason="openroad is not installed on this machine"
    ),
    pytest.mark.skipif(
        _REAL_SKY130_PNR_VARIANT is None,
        reason="no real sky130_fd_sc_hd LEF/liberty/GDS set resolves via list_pdks()",
    ),
    pytest.mark.usefixtures("real_build_identity_git"),
]

_CELL_LIBRARY = "sky130_fd_sc_hd"
#: Routed at the typical corner, repaired where it has violators to fix.
_ROUTE_CORNER = "tt_025C_1v80"
_ECO_CORNER = "ss_100C_1v60"
_BUFFER = "sky130_fd_sc_hd__buf_2"
_SIZES = ("_2", "_4", "_6", "_8", "_12", "_16")
#: sky130hd output pin names; the pin that drives a candidate net.
_OUTPUT_PINS = frozenset({"Y", "X", "Q", "Q_N", "COUT", "SUM", "HI", "LO"})

_RTL = """\
module tiny (
    input  wire       clk,
    input  wire       rst_n,
    input  wire [7:0] a_in,
    input  wire [7:0] b_in,
    output reg        done,
    output reg  [7:0] result,
    output wire [7:0] xor_out
);
    reg [7:0] a, b;
    reg       busy;
    assign xor_out = a_in ^ b_in;
    always @(posedge clk or negedge rst_n) begin
        if (!rst_n) begin
            a <= 8'b0; b <= 8'b0; busy <= 1'b0; done <= 1'b0; result <= 8'b0;
        end else if (a_in[0] && !busy) begin
            a <= a_in; b <= b_in; busy <= 1'b1; done <= 1'b0;
        end else if (busy) begin
            if (b == 8'b0) begin
                busy <= 1'b0; done <= 1'b1; result <= a;
            end else if (a > b) begin
                a <= a - b;
            end else begin
                b <= b - a;
            end
        end else begin
            done <= 1'b0;
        end
    end
endmodule
"""

_INSTANCE_RE = re.compile(
    r"^\s*(?P<cell>\S+)\s+(?P<instance>\S+)\s*\((?P<pins>.*?)\);",
    re.MULTILINE | re.DOTALL,
)
_PIN_RE = re.compile(r"\.(?P<pin>\w+)\((?P<net>[^()]*)\)")


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _instances(verilog: Path) -> list[dict]:
    text = verilog.read_text(encoding="utf-8")
    return [
        {
            "cell": match["cell"],
            "instance": match["instance"],
            "pins": [
                (match["instance"], pin["pin"], pin["net"].strip())
                for pin in _PIN_RE.finditer(match["pins"])
            ],
        }
        for match in _INSTANCE_RE.finditer(text)
    ]


def _edit_targets(work: Path) -> dict:
    """The highest-fanout signal net an instance drives, that driver, two
    of its loads, and a port-equivalent larger cell for the driver."""
    nets: dict[str, list[tuple[str, str]]] = {}
    for instance in _instances(work / "route" / "tiny.v"):
        for owner, pin, net in instance["pins"]:
            nets.setdefault(net, []).append((owner, pin))
    candidates = {
        net: pins
        for net, pins in nets.items()
        if len(pins) >= 3
        and not net.startswith(("a_in", "b_in", "clk", "rst_n"))
        and any(pin in _OUTPUT_PINS for _, pin in pins)
    }
    net = max(candidates, key=lambda name: len(candidates[name]))
    pins = candidates[net]
    driver = next(owner for owner, pin in pins if pin in _OUTPUT_PINS)
    loads = [f"{owner}/{pin}" for owner, pin in pins if owner != driver][:2]
    driver_cell = next(
        instance["cell"]
        for instance in _instances(work / "route" / "tiny.v")
        if instance["instance"] == driver
    )
    root, variant = _REAL_SKY130_PNR_VARIANT
    liberty = (
        Path(root)
        / variant
        / "libs.ref"
        / _CELL_LIBRARY
        / "lib"
        / f"{_CELL_LIBRARY}__{_ECO_CORNER}.lib"
    ).read_text(encoding="utf-8")
    cells = set(re.findall(r'cell\s*\(\s*"([^"]+)"', liberty))
    stem = re.sub(r"_\d+$", "", driver_cell)
    return {
        "net": net,
        "driver": driver,
        "driver_cell": driver_cell,
        "larger_cell": next(
            f"{stem}{size}" for size in _SIZES if f"{stem}{size}" in cells
        ),
        "loads": loads,
    }


@pytest.fixture(scope="module")
def routed(tmp_path_factory):
    """Route the design once at the typical corner, with its SPEF."""
    work = tmp_path_factory.mktemp("eco_live")
    root, variant = _REAL_SKY130_PNR_VARIANT
    saved = {name: os.environ.get(name) for name in ("PDK_ROOT", "PDK")}
    os.environ["PDK_ROOT"], os.environ["PDK"] = root, variant
    try:
        (work / "tiny.v").write_text(_RTL, encoding="utf-8")
        synth_request = _write_request(
            work / "synth_request.json",
            {
                "engine": "yosys",
                "sources": ["tiny.v"],
                "hdl_toplevel": "tiny",
                "pdk": {"cell_library": _CELL_LIBRARY, "corner": _ROUTE_CORNER},
            },
        )
        synth_report = run_synthesize(synth_request)
        request = _base_request(
            netlist=_synth_netlist_path(synth_request, "tiny", synth_report["run_id"]),
            hdl_toplevel="tiny",
            pdk={"cell_library": _CELL_LIBRARY, "corner": _ROUTE_CORNER},
            floorplan={
                "method": "utilization",
                "utilization_pct": 30,
                "aspect_ratio": 1.0,
                "core_margin_um": 2.0,
                "site": "unithd",
            },
            constraints={"clock_port": "clk", "clock_period_ns": 5.0},
            outputs={"dir": "route"},
            post_route_spef=True,
        )
        report = run_place_and_route(_write_request(work / "pnr_request.json", request))
        assert report["status"] == "ok", report["warnings"]
        stage = work / "route"
        return {
            "work": work,
            "request": str(work / "pnr_request.json"),
            "odb": stage / "tiny_route.odb",
            "def": stage / "tiny.def",
            "guides": stage / "tiny_route.guide",
            # tmp_path is no repository, so the response carries the plain path.
            "spef": Path(report["spef_sta"]["spef_path"]),
        }
    finally:
        for name, value in saved.items():
            if value is None:
                os.environ.pop(name, None)
            else:
                os.environ[name] = value


def _eco_request(routed: dict, tmp_path: Path) -> str:
    """The original run's request, trimmed for ``--eco`` and pointed at the
    slow corner."""
    request = json.loads(Path(routed["request"]).read_text(encoding="utf-8"))
    del request["post_route_spef"]
    request["pdk"]["corner"] = _ECO_CORNER
    request["outputs"] = {"dir": str(tmp_path / "eco")}
    return _write_request(tmp_path / "eco_request.json", request)


def _eco_document(routed: dict, tmp_path: Path, edits: list[dict], **inputs) -> str:
    document = {"odb": str(routed["odb"]), "spef": str(routed["spef"]), "edits": edits}
    document.update(inputs)
    return _write_request(tmp_path / "eco.json", document)


def _edits(routed: dict) -> list[dict]:
    targets = _edit_targets(routed["work"])
    return [
        {
            "op": "insert_buffer",
            "cell": _BUFFER,
            "net": targets["net"],
            "load_pins": targets["loads"],
        },
        {"op": "resize", "instance": targets["driver"], "cell": targets["larger_cell"]},
    ]


def _run_cli(request: str, eco: str, capsys) -> tuple[int, dict, str]:
    code = main(["place-and-route", request, "--eco", eco, "--format", "json"])
    captured = capsys.readouterr()
    return code, json.loads(captured.out if code == 0 else captured.err), captured.err


def test_eco_repairs_the_routed_odb(routed, tmp_path, capsys):
    targets = _edit_targets(routed["work"])
    inputs = [routed[name] for name in ("odb", "def", "guides", "spef")]
    hashes = {path: _sha256(path) for path in inputs}
    request = _eco_request(routed, tmp_path)

    code, report, err = _run_cli(
        request, _eco_document(routed, tmp_path, _edits(routed)), capsys
    )

    assert code == 0, err
    assert report["status"] == "ok"
    assert report["corner"] == _ECO_CORNER
    edits = report["eco"]["edits"]
    assert (edits["resize_count"], edits["buffer_count"]) == (1, 1)
    assert targets["net"] in edits["targeted_nets"]
    inserted = edits["inserted_buffers"][0]
    verilog = Path(report["verilog_path"]).read_text(encoding="utf-8")
    assert inserted["net"] == targets["net"]
    assert f"{_BUFFER} {inserted['instance']} (" in verilog
    assert f"{targets['larger_cell']} {targets['driver']} (" in verilog
    assert f"{targets['driver_cell']} {targets['driver']} (" not in verilog

    checks = report["eco"]["electrical_checks"]
    assert set(checks["before"]) == {"input_spef", "global_routing_estimate"}
    estimate = checks["before"]["global_routing_estimate"]["max_transition"]
    assert estimate["coverage"] == "checked" and estimate["violation_count"] > 0
    assert checks["after"]["parasitic_basis"] == "global_routing_estimate"
    assert checks["after"]["max_transition"]["violation_count"] == 0
    assert checks["after"]["max_capacitance"]["violation_count"] == 0

    placement = report["eco"]["placement"]
    # The legalizer may shift a neighbour of the inserted buffer; nothing
    # else that was not edited has a reason to move.
    assert placement["moved_instance_count"] <= 1, placement
    assert placement["filler_count"] > 0

    guides = report["eco"]["guide_changes"]
    assert guides["basis"] == "gcell_coverage"
    assert guides["targeted_changed_net_count"] >= 1
    assert isinstance(guides["untargeted_changed_net_count"], int)
    assert inserted["new_net"] in guides["new_nets"]

    routing = report["eco"]["routing"]
    assert routing["design_is_routed"] is True
    assert routing["route_drc_violation_count"] == 0
    assert routing["unrouted_net_count"] == 0

    # Both checks ran in the real engine and wrote their own reports.
    antennas = report["eco"]["antenna_checks"]
    for side in ("before", "after"):
        assert antennas[side]["antenna_violation_count"] is not None
        assert antennas[side]["antenna_violations"] is not None
        assert Path(antennas[side]["antenna_report_path"]).is_file()
    assert antennas["new_violating_nets"] is not None

    assert {path: _sha256(path) for path in inputs} == hashes
    assert report["eco"]["input"]["content_hash"] == f"sha256:{hashes[routed['odb']]}"


def test_repaired_def_is_accepted_by_sta_and_from_def(routed, tmp_path, capsys):
    request = _eco_request(routed, tmp_path)
    code, report, err = _run_cli(
        request, _eco_document(routed, tmp_path, _edits(routed)), capsys
    )
    assert code == 0, err

    sta_request = _write_request(
        tmp_path / "sta_request.json",
        {
            "def": report["def_path"],
            "pdk": {"cell_library": _CELL_LIBRARY, "corner": _ECO_CORNER},
            "constraints": {"clock_port": "clk", "clock_period_ns": 5.0},
        },
    )
    sta = run_sta(sta_request)
    assert sta["status"] == "ok" and sta["geometry_source"] == "routed"

    merge_request = _write_request(
        tmp_path / "merge_request.json",
        {"hdl_toplevel": "tiny", "pdk": {"cell_library": _CELL_LIBRARY}},
    )
    assert (
        main(
            [
                "place-and-route",
                merge_request,
                "--from-def",
                report["def_path"],
                "--format",
                "json",
            ]
        )
        == 0
    )
    merged = json.loads(capsys.readouterr().out)
    assert merged["status"] == "ok" and Path(merged["gds_path"]).is_file()


def test_eco_reads_a_def_with_its_guides(routed, tmp_path, capsys):
    request = _eco_request(routed, tmp_path)
    eco = _eco_document(routed, tmp_path, _edits(routed)[:1])
    document = json.loads(Path(eco).read_text(encoding="utf-8"))
    # `def` is a reserved word, so the document is edited rather than
    # passed as a keyword.
    del document["odb"]
    document["def"] = str(routed["def"])
    document["guides"] = str(routed["guides"])
    Path(eco).write_text(json.dumps(document), encoding="utf-8")

    code, report, err = _run_cli(request, eco, capsys)

    assert code == 0, err
    assert report["status"] == "ok"
    assert report["eco"]["input"]["kind"] == "def"
    assert report["eco"]["routing"]["route_drc_violation_count"] == 0
    before = report["eco"]["antenna_checks"]["before"]
    assert before["antenna_violation_count"] is not None


def test_eco_unknown_instance_is_rejected(routed, tmp_path, capsys):
    request = _eco_request(routed, tmp_path)
    eco = _eco_document(
        routed,
        tmp_path,
        [{"op": "resize", "instance": "_no_such_instance_", "cell": _BUFFER}],
    )
    code, error, _err = _run_cli(request, eco, capsys)
    assert code == 1
    assert "edits[0]: instance '_no_such_instance_'" in error["error"]["message"]
    assert not (tmp_path / "eco" / "tiny_eco.def").exists()


def test_eco_library_call(routed, tmp_path):
    """The library entry point behind the CLI, and its document errors."""
    request = _eco_request(routed, tmp_path)
    report = run_eco(request, _eco_document(routed, tmp_path, _edits(routed)))
    assert report["status"] == "ok"
    with pytest.raises(PlaceAndRouteError, match=r"edits\[0\] is missing"):
        run_eco(request, _eco_document(routed, tmp_path, [{"op": "resize"}]))
